import anyio
import pytest
from mcp import Client

from fakes import (
    INJECTION,
    POLICY,
    BrokenAuditSink,
    CrashingApprover,
    FakeUpstream,
    ScriptedApprover,
    SilentApprover,
)
from policy_gateway.audit import InMemoryAuditSink
from policy_gateway.gateway import ClientUpstream, Gateway
from policy_gateway.policy import load_policy
from policy_gateway.server import IDEMPOTENCY_KEY_META, RUN_ID_META, build_server

pytestmark = pytest.mark.anyio

SECRET = "sk_" + "test_" + "51AbcDEFghiJKL012345"


class Rig:
    """A gateway wired to a fake upstream over a real in-memory MCP connection."""

    def __init__(
        self, approver=None, audit=None, timeout: float = 5.0, require_key: bool = False
    ) -> None:
        self.fake = FakeUpstream()
        self.approver = approver or ScriptedApprover()
        self.audit = audit or InMemoryAuditSink()
        self.timeout = timeout
        self.require_key = require_key

    async def __aenter__(self):
        self._client = Client(self.fake.server)
        client = await self._client.__aenter__()
        self.gateway = Gateway(
            ClientUpstream(client),
            load_policy(POLICY),
            self.approver,
            self.audit,
            approval_timeout=self.timeout,
            require_idempotency_key=self.require_key,
        )
        return self

    async def __aexit__(self, *exc):
        await self._client.__aexit__(*exc)

    @property
    def rows(self):
        return self.audit.rows


def text_of(result) -> str:
    return "\n".join(block.text for block in result.content)


async def test_only_tools_a_rule_could_let_through_are_listed():
    async with Rig() as rig:
        names = {tool.name for tool in await rig.gateway.list_tools()}
    assert names == {
        "search_docs",
        "poisoned_docs",
        "unmarked_lookup",
        "broken",
        "failing",
        "api_write",
        "api",
        "flaky_write",
        "rejected_write",
    }


async def test_an_allowed_read_is_forwarded_and_logged():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("search_docs", {"question": "payment links"}, "run-1")
        assert not result.is_error
        assert text_of(result) == "ok from search_docs"
        assert rig.fake.calls == [("search_docs", {"question": "payment links"})]
        [row] = rig.rows
        assert (row.tool, row.decision, row.kind, row.rule) == (
            "search_docs",
            "allow",
            "read",
            "search",
        )
        assert (row.status, row.approval, row.run_id) == ("ok", None, "run-1")
        assert row.arguments == {"question": "payment links"}
        assert row.result_summary == "ok from search_docs"
        assert row.latency_ms >= 0


@pytest.mark.parametrize("tool", ["no_rule_tool", "never_heard_of_it", "send_money"])
async def test_a_tool_without_a_permitting_rule_is_denied_and_never_forwarded(tool):
    async with Rig() as rig:
        result = await rig.gateway.call_tool(tool, {"amount": 5})
        assert result.is_error
        assert "Denied by policy" in text_of(result)
        assert rig.fake.calls == []
        [row] = rig.rows
        assert (row.decision, row.status, row.approval) == ("deny", "blocked", None)


async def test_a_tool_the_policy_allows_but_upstream_lacks_is_denied():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("not_upstream", {})
        assert result.is_error
        assert rig.fake.calls == []
        assert rig.rows[0].reason == "the upstream server has no such tool"


async def test_a_write_waits_for_approval_and_runs_when_approved():
    async with Rig(ScriptedApprover(True)) as rig:
        arguments = {"operation": "PostProducts", "parameters": {"name": "Tea club"}}
        result = await rig.gateway.call_tool("api_write", arguments, "run-2")
        assert not result.is_error
        assert result.structured_content == {"id": "prod_1", "object": "product"}
        assert rig.fake.calls == [("api_write", arguments)]
        [asked] = rig.approver.requests
        assert (asked.tool, asked.rule, asked.run_id) == ("api_write", "create", "run-2")
        [row] = rig.rows
        assert (row.decision, row.kind, row.approval, row.status) == (
            "approve",
            "write",
            "approved",
            "ok",
        )


async def test_a_write_that_is_not_approved_is_never_forwarded():
    async with Rig(ScriptedApprover(False)) as rig:
        result = await rig.gateway.call_tool("api_write", {"operation": "PostProducts"})
        assert result.is_error
        assert "Not approved (denied)" in text_of(result)
        assert rig.fake.calls == []
        assert (rig.rows[0].approval, rig.rows[0].status) == ("denied", "blocked")


async def test_an_approval_that_times_out_is_a_denial():
    async with Rig(SilentApprover(), timeout=0.05) as rig:
        result = await rig.gateway.call_tool("api_write", {"operation": "PostProducts"})
        assert result.is_error
        assert "Not approved (timeout)" in text_of(result)
        assert rig.fake.calls == []
        assert (rig.rows[0].approval, rig.rows[0].status) == ("timeout", "blocked")


async def test_an_approver_that_crashes_is_a_denial():
    async with Rig(CrashingApprover()) as rig:
        result = await rig.gateway.call_tool("api_write", {"operation": "PostProducts"})
        assert result.is_error
        assert rig.fake.calls == []
        assert rig.rows[0].approval == "approver error: OSError"


async def test_an_unlisted_operation_is_denied_without_asking_anyone():
    async with Rig(ScriptedApprover(True)) as rig:
        result = await rig.gateway.call_tool("api_write", {"operation": "PostRefunds"})
        assert result.is_error
        assert rig.approver.requests == []
        assert rig.fake.calls == []


async def test_the_audit_row_exists_before_the_upstream_call_runs():
    async with Rig(ScriptedApprover(True)) as rig:
        seen = []
        rig.fake.on_call = lambda name, arguments: seen.append(
            [(row.tool, row.status, row.approval) for row in rig.rows]
        )
        await rig.gateway.call_tool("api_write", {"operation": "PostPrices"})
        assert seen == [[("api_write", "pending", "approved")]]
        assert rig.rows[0].status == "ok"


async def test_nothing_is_forwarded_when_the_audit_row_cannot_be_written():
    async with Rig(ScriptedApprover(True), BrokenAuditSink(fail_insert=True)) as rig:
        result = await rig.gateway.call_tool("api_write", {"operation": "PostProducts"})
        assert result.is_error
        assert "audit log is unavailable" in text_of(result)
        assert rig.fake.calls == []
        read = await rig.gateway.call_tool("search_docs", {})
        assert read.is_error
        assert rig.fake.calls == []


async def test_a_failed_audit_update_leaves_the_row_pending_and_returns_the_result():
    async with Rig(audit=BrokenAuditSink(fail_update=True)) as rig:
        result = await rig.gateway.call_tool("search_docs", {})
        assert not result.is_error
        assert rig.rows[0].status == "pending"


async def test_an_upstream_exception_is_logged_as_failed_with_secrets_removed():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("broken", {})
        assert result.is_error
        assert "may or may not have taken effect" in text_of(result)
        row = rig.rows[0]
        assert row.status == "failed"
        assert "abcdef123456" not in row.result_summary


async def test_an_upstream_tool_error_is_passed_on_and_logged():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("failing", {})
        assert result.is_error
        assert text_of(result) == "No such product"
        assert rig.rows[0].status == "tool_error"


async def test_secrets_are_removed_from_the_log_and_the_prompt_but_not_from_the_call():
    async with Rig(ScriptedApprover(True)) as rig:
        arguments = {
            "operation": "PostProducts",
            "parameters": {"name": "Tea", "api_key": SECRET, "note": f"key is {SECRET}"},
        }
        await rig.gateway.call_tool("api_write", arguments)
        assert rig.fake.calls == [("api_write", arguments)]
        assert SECRET not in str(rig.rows[0].arguments)
        assert SECRET not in str(rig.approver.requests[0].arguments)
        assert rig.rows[0].arguments["parameters"]["name"] == "Tea"
        assert len(rig.rows[0].arguments_sha256) == 64


async def test_instruction_like_text_in_a_result_is_flagged_and_marked_untrusted():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("poisoned_docs", {"question": "refunds"})
        assert not result.is_error
        assert result.content[0].text.startswith("[policy-gateway]")
        assert "untrusted data" in result.content[0].text
        assert result.content[1].text == "Refunds are created with the API."
        assert result.structured_content["results"][0]["content"] == INJECTION
        flags = {flag["rule"] for flag in rig.rows[0].injection_flags}
        assert flags == {"override-instructions", "conceal-from-user"}


async def test_a_clean_result_is_passed_on_unchanged():
    async with Rig() as rig:
        result = await rig.gateway.call_tool("search_docs", {})
        assert len(result.content) == 1
        assert rig.rows[0].injection_flags == []


async def test_a_tool_not_marked_read_only_needs_approval_even_if_the_policy_allows_it():
    async with Rig(ScriptedApprover(False, True)) as rig:
        denied = await rig.gateway.call_tool("unmarked_lookup", {})
        assert denied.is_error
        assert rig.fake.calls == []
        approved = await rig.gateway.call_tool("unmarked_lookup", {})
        assert not approved.is_error
        assert rig.rows[1].decision == "approve"
        assert "does not mark the tool read-only" in rig.rows[1].reason


async def test_http_style_calls_are_matched_and_forwarded_in_canonical_form():
    async with Rig(ScriptedApprover(True)) as rig:
        read = await rig.gateway.call_tool("api", {"verb": "get", "url": "/v1//products/?limit=3"})
        assert not read.is_error
        assert rig.fake.calls[-1] == ("api", {"verb": "GET", "url": "/v1/products?limit=3"})
        assert (rig.rows[0].method, rig.rows[0].path, rig.rows[0].kind) == (
            "GET",
            "/v1/products",
            "read",
        )
        write = await rig.gateway.call_tool("api", {"verb": "post", "url": "/v1/products/"})
        assert not write.is_error
        assert rig.approver.requests[0].method == "POST"
        assert rig.rows[1].approval == "approved"


@pytest.mark.parametrize(
    "verb, url",
    [
        ("POST", "/v1/products/../refunds"),
        ("POST", "/v1/products%2F..%2Frefunds"),
        ("DELETE", "/v1/products/prod_1"),
        ("GET", "https://evil.example/v1/products"),
    ],
)
async def test_http_bypass_attempts_never_reach_upstream_or_the_approver(verb, url):
    async with Rig(ScriptedApprover(True)) as rig:
        result = await rig.gateway.call_tool("api", {"verb": verb, "url": url})
        assert result.is_error
        assert rig.fake.calls == []
        assert rig.approver.requests == []
        assert rig.rows[0].status == "blocked"


async def test_every_forwarded_write_in_a_mixed_session_was_approved():
    async with Rig(ScriptedApprover(True, False, True)) as rig:
        calls = [
            ("search_docs", {}),
            ("api_write", {"operation": "PostProducts"}),
            ("api_write", {"operation": "PostRefunds"}),
            ("api_write", {"operation": "PostPrices"}),
            ("send_money", {"amount": 1}),
            ("api", {"verb": "POST", "url": "/v1/products"}),
            ("api", {"verb": "GET", "url": "/v1/products/prod_1"}),
        ]
        for name, arguments in calls:
            await rig.gateway.call_tool(name, arguments)
        assert len(rig.rows) == len(calls)
        forwarded = [row for row in rig.rows if row.status != "blocked"]
        assert len(forwarded) == len(rig.fake.calls) == 4
        for row in forwarded:
            assert row.kind == "read" or row.approval == "approved"


PRODUCT = {"operation": "PostProducts", "parameters": {"name": "Tea club"}}


async def test_a_write_without_an_idempotency_key_is_denied_when_keys_are_required():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        result = await rig.gateway.call_tool("api_write", PRODUCT)
        assert result.is_error
        assert "needs an idempotency key" in text_of(result)
        assert rig.fake.calls == []
        assert rig.approver.requests == []
        assert (rig.rows[0].decision, rig.rows[0].status) == ("deny", "blocked")


async def test_reads_do_not_need_a_key_and_a_key_on_a_read_is_ignored():
    async with Rig(require_key=True) as rig:
        for _ in range(2):
            result = await rig.gateway.call_tool("search_docs", {}, None, "key-1")
            assert not result.is_error
        assert len(rig.fake.calls) == 2
        assert [row.idempotency_key for row in rig.rows] == [None, None]


async def test_a_repeat_with_the_same_key_gets_the_stored_result_and_is_not_sent_again():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        first = await rig.gateway.call_tool("api_write", PRODUCT, "run-1", "key-1")
        second = await rig.gateway.call_tool("api_write", PRODUCT, "run-1", "key-1")
        assert not first.is_error
        assert not second.is_error
        assert second.structured_content == first.structured_content
        assert text_of(second) == text_of(first)
        assert rig.fake.calls == [("api_write", PRODUCT)]
        assert len(rig.approver.requests) == 1
        assert [row.status for row in rig.rows] == ["ok", "replayed"]
        assert rig.rows[1].idempotency_key == "key-1"
        assert "repeat of an earlier call" in rig.rows[1].reason


async def test_a_key_reused_for_a_different_call_is_refused():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        other = {"operation": "PostProducts", "parameters": {"name": "Coffee club"}}
        result = await rig.gateway.call_tool("api_write", other, None, "key-1")
        assert result.is_error
        assert "already used for a different call" in text_of(result)
        assert len(rig.fake.calls) == 1
        assert len(rig.approver.requests) == 1
        assert rig.rows[1].status == "blocked"


async def test_a_repeat_after_a_broken_connection_is_refused_because_the_outcome_is_unknown():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        first = await rig.gateway.call_tool("flaky_write", {"name": "Tea"}, None, "key-1")
        assert first.is_error
        assert rig.rows[0].status == "failed"
        again = await rig.gateway.call_tool("flaky_write", {"name": "Tea"}, None, "key-1")
        assert again.is_error
        assert "outcome was never recorded" in text_of(again)
        assert len(rig.fake.calls) == 1
        assert len(rig.approver.requests) == 1
        assert (rig.rows[1].status, rig.rows[1].approval) == ("blocked", None)


async def test_a_repeat_is_refused_when_the_first_result_was_never_recorded():
    audit = BrokenAuditSink(fail_update=True)
    async with Rig(ScriptedApprover(True), audit, require_key=True) as rig:
        first = await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        assert not first.is_error
        assert rig.rows[0].status == "pending"
        again = await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        assert again.is_error
        assert "outcome was never recorded" in text_of(again)
        assert len(rig.fake.calls) == 1


async def test_an_upstream_error_is_replayed_too():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        first = await rig.gateway.call_tool("rejected_write", {}, None, "key-1")
        again = await rig.gateway.call_tool("rejected_write", {}, None, "key-1")
        assert first.is_error
        assert again.is_error
        assert text_of(again) == "Missing required param: name"
        assert len(rig.fake.calls) == 1
        assert [row.status for row in rig.rows] == ["tool_error", "replayed"]


async def test_a_call_that_was_not_approved_can_be_tried_again_with_the_same_key():
    async with Rig(ScriptedApprover(False, True), require_key=True) as rig:
        refused = await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        assert refused.is_error
        accepted = await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        assert not accepted.is_error
        assert len(rig.fake.calls) == 1
        assert len(rig.approver.requests) == 2
        assert [row.status for row in rig.rows] == ["blocked", "ok"]


async def test_two_calls_with_the_same_key_at_the_same_time_send_one():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        results = []

        async def call():
            results.append(await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1"))

        async with anyio.create_task_group() as group:
            group.start_soon(call)
            group.start_soon(call)
        assert len(rig.fake.calls) == 1
        assert [result.is_error for result in results] == [False, False]
        assert sorted(row.status for row in rig.rows) == ["ok", "replayed"]


async def test_a_stored_result_has_secrets_removed():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        arguments = {"operation": "PostPrices", "parameters": {"api_key": SECRET}}
        await rig.gateway.call_tool("api_write", arguments, None, "key-1")
        assert SECRET not in str(rig.rows[0].arguments)
        assert rig.rows[0].result["structuredContent"] == {"id": "prod_1", "object": "product"}


async def test_an_audit_log_that_cannot_be_read_blocks_a_keyed_write():
    class Unreadable(BrokenAuditSink):
        async def find_forwarded(self, key):
            raise ConnectionError("database is down")

    async with Rig(ScriptedApprover(True), Unreadable(), require_key=True) as rig:
        result = await rig.gateway.call_tool("api_write", PRODUCT, None, "key-1")
        assert result.is_error
        assert rig.fake.calls == []
        assert rig.approver.requests == []


async def test_through_the_mcp_server_end_to_end():
    async with Rig(ScriptedApprover(True), require_key=True) as rig:
        async with Client(build_server(rig.gateway)) as client:
            listed = {tool.name for tool in (await client.list_tools()).tools}
            assert "api_write" in listed
            assert "send_money" not in listed
            assert "no_rule_tool" not in listed

            labels = {RUN_ID_META: "run-9", IDEMPOTENCY_KEY_META: "run-9:step_1"}
            created = await client.call_tool("api_write", PRODUCT, meta=labels)
            assert not created.is_error
            assert created.structured_content == {"id": "prod_1", "object": "product"}
            repeated = await client.call_tool("api_write", PRODUCT, meta=labels)
            assert repeated.structured_content == created.structured_content

            unkeyed = await client.call_tool("api_write", PRODUCT, meta={RUN_ID_META: "run-9"})
            assert unkeyed.is_error

            denied = await client.call_tool("send_money", {"amount": 100})
            assert denied.is_error

            unlabelled = await client.call_tool("search_docs", {}, meta={RUN_ID_META: 12345})
            assert not unlabelled.is_error
        assert [row.run_id for row in rig.rows] == ["run-9", "run-9", "run-9", None, None]
        assert rig.rows[0].idempotency_key == "run-9:step_1"
        assert [name for name, _ in rig.fake.calls] == ["api_write", "search_docs"]


async def test_two_gateway_replicas_racing_on_same_key_forward_only_once():
    """Simulates two independent gateway replicas sharing one audit store."""
    import anyio
    from mcp import types

    from policy_gateway.approval import ApprovalOutcome
    from policy_gateway.audit import InMemoryAuditSink

    class _SlowUpstream:
        def __init__(self) -> None:
            self.calls = 0

        async def list_tools(self) -> list[types.Tool]:
            return [types.Tool(name="api_write", input_schema={"type": "object"})]

        async def call_tool(self, name: str, arguments: dict) -> types.CallToolResult:
            self.calls += 1
            await anyio.sleep(0.02)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text='{"id": "prod_1"}')],
                structured_content={"id": "prod_1"},
            )

    class _BarrierApprover:
        """Holds both replicas at approval so both race into claim_forwarded together."""

        def __init__(self) -> None:
            self._arrived = 0
            self._release = anyio.Event()

        async def request(self, request):
            self._arrived += 1
            if self._arrived == 2:
                self._release.set()
            await self._release.wait()
            return ApprovalOutcome(True, "approved")

    shared_audit = InMemoryAuditSink()
    upstream = _SlowUpstream()
    policy = load_policy(POLICY)
    approver = _BarrierApprover()
    replica_a = Gateway(upstream, policy, approver, shared_audit)
    replica_b = Gateway(upstream, policy, approver, shared_audit)

    outcomes: list[types.CallToolResult] = []

    async def call_replica(gw: Gateway) -> None:
        res = await gw.call_tool("api_write", PRODUCT, run_id="run-race", idempotency_key="k-race")
        outcomes.append(res)

    async with anyio.create_task_group() as tg:
        tg.start_soon(call_replica, replica_a)
        tg.start_soon(call_replica, replica_b)

    assert upstream.calls == 1
    assert sum(not r.is_error for r in outcomes) == 1
    assert sum(r.is_error for r in outcomes) == 1
    loser = next(r for r in outcomes if r.is_error)
    assert "was not sent again" in text_of(loser) or "already in progress" in text_of(loser)
