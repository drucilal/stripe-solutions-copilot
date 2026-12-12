"""Verify every benchmark scenario's reference solution passes end-to-end offline."""

from collections import defaultdict
from typing import Any

import pytest

from copilot.agent.tools import ToolResult
from copilot.evals.benchmark.reference import REFERENCE_SOLUTIONS, execute_reference
from copilot.evals.benchmark.sandbox import StripeSandbox
from copilot.evals.benchmark.scenario import SCENARIO_DIR, load_scenarios

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class InMemoryStripe:
    """Minimal Stripe simulator backing both MCP writes and direct REST collection/cleanup."""

    def __init__(self) -> None:
        self._seq = 0
        self.store: dict[str, dict[str, dict]] = defaultdict(dict)

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self._seq}"

    async def call(
        self, name: str, arguments: dict[str, Any], *, idempotency_key: str | None = None
    ) -> ToolResult:
        assert name == "stripe_api_write"
        op = arguments["stripe_api_operation_id"]
        params = dict(arguments["parameters"])
        meta = dict(params.get("metadata") or {})

        if op == "PostProducts":
            obj = {
                "id": self._next_id("prod"),
                "name": params["name"],
                "active": True,
                "metadata": meta,
            }
            self.store["/v1/products"][obj["id"]] = obj
        elif op == "PostPrices":
            recurring = params.get("recurring")
            obj = {
                "id": self._next_id("price"),
                "product": params["product"],
                "unit_amount": params["unit_amount"],
                "currency": params["currency"],
                "type": "recurring" if recurring else "one_time",
                "active": True,
                "metadata": meta,
            }
            if recurring:
                obj["recurring"] = recurring
            self.store["/v1/prices"][obj["id"]] = obj
        elif op == "PostPaymentLinks":
            obj = {
                "id": self._next_id("plink"),
                "active": True,
                "url": "https://buy.stripe.com/test_123",
                "allow_promotion_codes": params.get("allow_promotion_codes", False),
                "billing_address_collection": params.get("billing_address_collection", "auto"),
                "_line_items": [
                    {"price": {"id": item["price"]}, "quantity": item["quantity"]}
                    for item in params["line_items"]
                ],
                "metadata": meta,
            }
            self.store["/v1/payment_links"][obj["id"]] = obj
        elif op == "PostCoupons":
            obj = {
                "id": self._next_id("cpn"),
                "duration": params["duration"],
                "valid": True,
                "metadata": meta,
            }
            for key in ("percent_off", "amount_off", "currency", "duration_in_months", "applies_to"):
                if key in params:
                    obj[key] = params[key]
            self.store["/v1/coupons"][obj["id"]] = obj
        elif op == "PostPromotionCodes":
            obj = {
                "id": self._next_id("promo"),
                "code": params["code"],
                "active": True,
                "promotion": params["promotion"],
                "metadata": meta,
            }
            if "max_redemptions" in params:
                obj["max_redemptions"] = params["max_redemptions"]
            self.store["/v1/promotion_codes"][obj["id"]] = obj
        elif op == "PostCustomers":
            obj = {
                "id": self._next_id("cus"),
                "name": params.get("name"),
                "email": params.get("email"),
                "metadata": meta,
            }
            self.store["/v1/customers"][obj["id"]] = obj
        elif op == "PostCheckoutSessions":
            obj = {
                "id": self._next_id("cs"),
                "mode": params["mode"],
                "status": "open",
                "success_url": params["success_url"],
                "cancel_url": params["cancel_url"],
                "allow_promotion_codes": params.get("allow_promotion_codes", False),
                "_line_items": [
                    {"price": {"id": item["price"]}, "quantity": item["quantity"]}
                    for item in params["line_items"]
                ],
                "metadata": meta,
            }
            self.store["/v1/checkout/sessions"][obj["id"]] = obj
        elif op == "PostInvoices":
            obj = {
                "id": self._next_id("in"),
                "customer": params["customer"],
                "currency": params["currency"],
                "status": "draft",
                "amount_due": 0,
                "lines": {"object": "list", "data": [], "has_more": False},
                "metadata": meta,
            }
            self.store["/v1/invoices"][obj["id"]] = obj
        elif op == "PostInvoiceitems":
            obj = {
                "id": self._next_id("ii"),
                "customer": params["customer"],
                "invoice": params.get("invoice"),
                "amount": params["amount"],
                "currency": params["currency"],
                "description": params.get("description"),
                "metadata": meta,
            }
            self.store["/v1/invoiceitems"][obj["id"]] = obj
            if obj["invoice"] in self.store["/v1/invoices"]:
                inv = self.store["/v1/invoices"][obj["invoice"]]
                inv["lines"]["data"].append({"amount": obj["amount"]})
                inv["amount_due"] += obj["amount"]
        elif op == "PostWebhookEndpoints":
            obj = {
                "id": self._next_id("we"),
                "url": params["url"],
                "status": "enabled",
                "enabled_events": params["enabled_events"],
                "metadata": meta,
            }
            self.store["/v1/webhook_endpoints"][obj["id"]] = obj
        elif op == "PostBillingPortalConfigurations":
            obj = {
                "id": self._next_id("bpc"),
                "active": True,
                "features": params["features"],
                "metadata": meta,
            }
            self.store["/v1/billing_portal/configurations"][obj["id"]] = obj
        else:
            return ToolResult(True, f"unsupported operation {op}")

        return ToolResult(False, "", obj)

    def get(self, path: str, params: dict | None = None) -> tuple[int, dict]:
        if path.endswith("/line_items"):
            parent_path, obj_id, _ = path.rsplit("/", 2)
            obj = self.store[parent_path].get(obj_id)
            return (200, {"data": obj["_line_items"]}) if obj else (404, {})
        if path in self.store:
            return 200, {"data": list(self.store[path].values()), "has_more": False}
        return 200, {"data": [], "has_more": False}

    def post(self, path: str, data: dict | None = None) -> tuple[int, dict]:
        if path.endswith("/expire"):
            session_id = path.split("/")[-2]
            self.store["/v1/checkout/sessions"][session_id]["status"] = "expired"
            return 200, {"id": session_id}
        parent, obj_id = path.rsplit("/", 1)
        if obj_id in self.store[parent] and data and data.get("active") == "false":
            self.store[parent][obj_id]["active"] = False
        return 200, {"id": obj_id}

    def delete(self, path: str) -> tuple[int, dict]:
        parent, obj_id = path.rsplit("/", 1)
        self.store[parent].pop(obj_id, None)
        return 200, {"deleted": True}


async def test_all_34_reference_solutions_match_scenarios_and_score_100_percent():
    scenarios = load_scenarios(SCENARIO_DIR)
    assert set(REFERENCE_SOLUTIONS) == {s.id for s in scenarios}

    for scenario in scenarios:
        steps = REFERENCE_SOLUTIONS[scenario.id]
        # Verify every reference step stays within scenario operation limits.
        counts: dict[str, int] = {}
        for step in steps:
            assert step.operation_id in scenario.operations, (scenario.id, step.operation_id)
            counts[step.operation_id] = counts.get(step.operation_id, 0) + 1
            assert counts[step.operation_id] <= scenario.operations[step.operation_id].max_calls

        sim = InMemoryStripe()
        sandbox = StripeSandbox(sim)
        result = await execute_reference(scenario, sim, sandbox, cleanup=True)
        assert result["passed"] is True, result
        assert result["errors"] == [], result
        assert result["cleanup_errors"] == [], result
        assert result["failed_checks"] == [], result
        # Verify cleanup removed or deactivated every created object.
        remaining = sandbox.collect(result["run_id"])
        for kind, objs in remaining.items():
            if kind in ("payment_link", "promotion_code", "portal_configuration", "price"):
                assert all(o.get("active") is False for o in objs), (scenario.id, kind)
            elif kind == "checkout_session":
                assert all(o.get("status") == "expired" for o in objs), (scenario.id, kind)
            else:
                pytest.fail(f"{scenario.id}: {kind} objects left behind: {objs}")
