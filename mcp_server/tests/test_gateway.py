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
from policy_gateway.server import RUN_ID_META, build_server

pytestmark = pytest.mark.anyio

SECRET = "sk_" + "test_" + "51AbcDEFghiJKL012345"


class Rig:
    """A gateway wired to a fake upstream over a real in-memory MCP connection."""

    def __init__(self, approver=None, audit=None, timeout: float = 5.0) -> None:
        self.fake = FakeUpstream()
        self.approver = approver or ScriptedApprover()
        self.audit = audit or InMemoryAuditSink()
        self.timeout = timeout

    async def __aenter__(self):
        self._client = Client(self.fake.server)
        client = await self._client.__aenter__()
        self.gateway = Gateway(
            ClientUpstream(client),
            load_policy(POLICY),
            self.approver,
            self.audit,
            approval_timeout=self.timeout,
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


async def test_through_the_mcp_server_end_to_end():
    async with Rig(ScriptedApprover(True)) as rig:
        async with Client(build_server(rig.gateway)) as client:
            listed = {tool.name for tool in (await client.list_tools()).tools}
            assert "api_write" in listed
            assert "send_money" not in listed
            assert "no_rule_tool" not in listed

            created = await client.call_tool(
                "api_write", {"operation": "PostProducts"}, meta={RUN_ID_META: "run-9"}
            )
            assert not created.is_error
            assert created.structured_content == {"id": "prod_1", "object": "product"}

            denied = await client.call_tool("send_money", {"amount": 100})
            assert denied.is_error

            unlabelled = await client.call_tool("search_docs", {}, meta={RUN_ID_META: 12345})
            assert not unlabelled.is_error
        assert [row.run_id for row in rig.rows] == ["run-9", None, None]
        assert [name for name, _ in rig.fake.calls] == ["api_write", "search_docs"]
