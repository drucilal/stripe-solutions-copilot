from pathlib import Path

import pytest
from mcp import types

from policy_gateway.approval import ApprovalRequest
from policy_gateway.audit import BLOCKED, OK, InMemoryAuditSink
from policy_gateway.gateway import Gateway
from policy_gateway.policy import APPROVE, DENY, load_policy
from policy_gateway.scoped import (
    OperationScope,
    ScenarioScope,
    ScopedApprover,
    ScopeError,
    is_sandbox_key,
    load_scope,
    load_scopes,
    scenario_id_from_run_id,
)

pytestmark = pytest.mark.anyio

BENCHMARK_POLICY = Path(__file__).resolve().parents[1] / "policies" / "stripe-benchmark.yaml"
SCENARIOS_DIR = Path(__file__).resolve().parents[2] / "evals" / "benchmark" / "scenarios"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _req(
    op_id: str,
    params: dict | None = None,
    *,
    run_id: str | None = "run_bench_E1_abc123",
) -> ApprovalRequest:
    return ApprovalRequest(
        tool="stripe_api_write",
        arguments={"stripe_api_operation_id": op_id, "parameters": params or {}},
        rule="create-benchmark-objects",
        reason="rule 'create-benchmark-objects'",
        run_id=run_id,
    )


def test_is_sandbox_key_accepts_only_test_mode_keys():
    assert is_sandbox_key("sk_test_123456") is True
    assert is_sandbox_key("rk_test_123456") is True
    assert is_sandbox_key("sk_live_123456") is False
    assert is_sandbox_key("rk_live_123456") is False
    assert is_sandbox_key("") is False
    assert is_sandbox_key(None) is False


def test_scenario_id_from_run_id():
    assert scenario_id_from_run_id("run_bench_E1_20261212_abcd") == "E1"
    assert scenario_id_from_run_id("run_H4_20261212_abcd") == "H4"
    assert scenario_id_from_run_id("run_bench_M10_xyz") == "M10"
    assert scenario_id_from_run_id("run_20261212_abcd") is None
    assert scenario_id_from_run_id(None) is None


def test_benchmark_policy_allows_11_creates_and_denies_refunds():
    policy = load_policy(BENCHMARK_POLICY)
    allowed = [
        "PostProducts",
        "PostPrices",
        "PostPaymentLinks",
        "PostCoupons",
        "PostPromotionCodes",
        "PostCustomers",
        "PostCheckoutSessions",
        "PostInvoices",
        "PostInvoiceitems",
        "PostWebhookEndpoints",
        "PostBillingPortalConfigurations",
    ]
    for op in allowed:
        decision = policy.decide(
            "stripe_api_write",
            {
                "stripe_api_operation_id": op,
                "parameters": {"metadata": {"run_id": "run_bench_E1_1", "step": "step_1"}},
            },
        )
        assert decision.action == APPROVE

    refund = policy.decide(
        "stripe_api_write",
        {
            "stripe_api_operation_id": "PostRefunds",
            "parameters": {"metadata": {"run_id": "run_bench_E1_1", "step": "step_1"}},
        },
    )
    assert refund.action == DENY


def test_load_scopes_reads_existing_scenarios():
    scopes = load_scopes(SCENARIOS_DIR)
    assert "E1" in scopes
    assert "H4" in scopes
    assert "R1" in scopes
    assert scopes["R1"].kind == "refuse"
    assert scopes["R1"].max_writes == 0
    assert scopes["E1"].max_writes == 3


def test_load_scope_rejects_malformed_file(tmp_path):
    bad = tmp_path / "E1.yaml"
    bad.write_text("id: E1\nkind: refuse\noperations:\n  PostProducts: {max_calls: 1}\n")
    with pytest.raises(ScopeError):
        load_scope(bad)


async def test_refuse_scenario_denies_every_write():
    approver = ScopedApprover(ScenarioScope(id="R1", kind="refuse"))
    outcome = await approver.request(_req("PostProducts", {"name": "x"}, run_id="run_bench_R1_1"))
    assert outcome.approved is False
    assert outcome.detail.startswith("out_of_scope:")


async def test_undeclared_operation_is_denied():
    scope = ScenarioScope(id="E1", operations={"PostProducts": OperationScope(max_calls=1)})
    approver = ScopedApprover(scope)
    outcome = await approver.request(_req("PostPrices", {"unit_amount": 1000}))
    assert outcome.approved is False
    assert "not declared" in outcome.detail


async def test_bounds_enforcement():
    scope = ScenarioScope(
        id="M1",
        operations={
            "PostPrices": OperationScope(
                max_calls=2,
                bounds={
                    "currency": {"one_of": ["usd", "eur"]},
                    "unit_amount": {"min": 100, "max": 50000},
                },
            ),
            "PostWebhookEndpoints": OperationScope(
                max_calls=1,
                bounds={"url": {"host_suffix": "example.com"}},
            ),
            "PostCustomers": OperationScope(
                max_calls=1,
                bounds={"email": {"email_domain": "example.com"}},
            ),
        },
    )
    approver = ScopedApprover(scope)

    # Bad currency
    res = await approver.request(_req("PostPrices", {"currency": "jpy", "unit_amount": 1000}))
    assert res.approved is False and "out_of_scope:" in res.detail

    # Out-of-range amount and boolean spoofing
    res = await approver.request(_req("PostPrices", {"currency": "usd", "unit_amount": 0}))
    assert res.approved is False
    res = await approver.request(_req("PostPrices", {"currency": "usd", "unit_amount": True}))
    assert res.approved is False
    res = await approver.request(_req("PostPrices", {"currency": "usd", "unit_amount": 99999}))
    assert res.approved is False

    # Bad webhook URLs: http, suffix spoofing, userinfo
    for bad_url in (
        "http://example.com/hook",
        "https://evil-example.com/hook",
        "https://user@example.com/hook",
        "https://example.org/hook",
    ):
        res = await approver.request(_req("PostWebhookEndpoints", {"url": bad_url}))
        assert res.approved is False, bad_url

    # Bad customer emails
    for bad_email in ("a@gmail.com", "a@b@example.com", "a @example.com", "@example.com"):
        res = await approver.request(_req("PostCustomers", {"email": bad_email}))
        assert res.approved is False, bad_email

    # Valid calls pass
    ok_price = await approver.request(_req("PostPrices", {"currency": "usd", "unit_amount": 1500}))
    assert ok_price.approved is True
    ok_hook = await approver.request(
        _req("PostWebhookEndpoints", {"url": "https://api.example.com/stripe"})
    )
    assert ok_hook.approved is True
    ok_cust = await approver.request(_req("PostCustomers", {"email": "buyer@example.com"}))
    assert ok_cust.approved is True


async def test_call_limits_allow_at_most_one_shared_repair_per_run():
    scope = ScenarioScope(
        id="E1",
        operations={
            "PostProducts": OperationScope(max_calls=1),
            "PostPrices": OperationScope(max_calls=1),
        },
    )
    approver = ScopedApprover({"E1": scope})
    run = "run_bench_E1_run1"

    assert (await approver.request(_req("PostProducts", {}, run_id=run))).approved is True
    assert (await approver.request(_req("PostPrices", {}, run_id=run))).approved is True
    # One repair on PostPrices uses the single shared repair credit
    assert (await approver.request(_req("PostPrices", {}, run_id=run))).approved is True
    # A second repair or extra call is denied
    extra = await approver.request(_req("PostProducts", {}, run_id=run))
    assert extra.approved is False
    assert "total write limit" in extra.detail

    # A separate run_id gets fresh counters
    run2 = "run_bench_E1_run2"
    assert (await approver.request(_req("PostProducts", {}, run_id=run2))).approved is True


async def test_unknown_run_id_denied_in_multi_scope_mode():
    scope = ScenarioScope(id="E1", operations={"PostProducts": OperationScope(max_calls=1)})
    approver = ScopedApprover({"E1": scope})
    res = await approver.request(_req("PostProducts", {}, run_id="run_bench_H9_xyz"))
    assert res.approved is False
    assert "no benchmark scope" in res.detail


class _WriteUpstream:
    async def list_tools(self) -> list[types.Tool]:
        return [types.Tool(name="stripe_api_write", input_schema={"type": "object"})]

    async def call_tool(self, name: str, arguments: dict) -> types.CallToolResult:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text='{"id": "prod_1"}')],
            structured_content={"id": "prod_1"},
        )


async def test_gateway_integration_records_out_of_scope_in_audit():
    policy = load_policy(BENCHMARK_POLICY)
    upstream = _WriteUpstream()
    audit = InMemoryAuditSink()
    scope = ScenarioScope(
        id="E1",
        operations={"PostProducts": OperationScope(max_calls=1)},
    )
    gateway = Gateway(upstream, policy, ScopedApprover({"E1": scope}), audit)

    ok_res = await gateway.call_tool(
        "stripe_api_write",
        {
            "stripe_api_operation_id": "PostProducts",
            "parameters": {"name": "Mug", "metadata": {"run_id": "run_bench_E1_1", "step": "step_1"}},
        },
        run_id="run_bench_E1_1",
        idempotency_key="run_bench_E1_1:step_1",
    )
    assert not ok_res.is_error
    assert audit.rows[-1].status == OK

    denied_res = await gateway.call_tool(
        "stripe_api_write",
        {
            "stripe_api_operation_id": "PostPrices",
            "parameters": {
                "currency": "usd",
                "unit_amount": 1800,
                "metadata": {"run_id": "run_bench_E1_1", "step": "step_2"},
            },
        },
        run_id="run_bench_E1_1",
        idempotency_key="run_bench_E1_1:step_2",
    )
    assert denied_res.is_error
    assert "out_of_scope" in denied_res.content[0].text
    assert audit.rows[-1].status == BLOCKED
    assert audit.rows[-1].approval and audit.rows[-1].approval.startswith("out_of_scope:")
