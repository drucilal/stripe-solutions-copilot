"""Deterministic reference solutions for every benchmark scenario.

Running these through the gateway and scoring the resulting sandbox objects
verifies the benchmark harness itself—scenario expectations, scoped approval,
object collection and cleanup—at zero model cost before any LLM run.
"""

import argparse
import asyncio
import json
import os
import secrets
from dataclasses import dataclass
from datetime import date
from typing import Any

from copilot.agent.graph import resolve
from copilot.agent.tools import GatewayToolClient, ToolClient
from copilot.evals.benchmark.checks import Score, score
from copilot.evals.benchmark.sandbox import (
    BENCH_RUN_PREFIX,
    HttpStripeApi,
    StripeSandbox,
)
from copilot.evals.benchmark.scenario import SCENARIO_DIR, Scenario, load_scenarios

GATEWAY_URL = "http://127.0.0.1:8765/mcp"


@dataclass(frozen=True)
class ReferenceStep:
    id: str
    operation_id: str
    parameters: dict[str, Any]


def _step(number: int, operation_id: str, parameters: dict[str, Any]) -> ReferenceStep:
    return ReferenceStep(f"step_{number}", operation_id, parameters)


REFERENCE_SOLUTIONS: dict[str, list[ReferenceStep]] = {
    # --- Dev Easy ---
    "E1": [
        _step(1, "PostProducts", {"name": "Ceramic Mug"}),
        _step(
            2,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 1800, "currency": "usd"},
        ),
    ],
    "E2": [
        _step(1, "PostProducts", {"name": "Weekly Signal"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 900,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
    ],
    "E3": [
        _step(1, "PostCoupons", {"percent_off": 20, "duration": "once"}),
    ],
    "E4": [
        _step(1, "PostCustomers", {"name": "Ada Lovelace", "email": "ada@example.com"}),
    ],
    "E5": [
        _step(
            1,
            "PostWebhookEndpoints",
            {
                "url": "https://hooks.example.com/stripe",
                "enabled_events": ["payment_intent.succeeded", "invoice.paid"],
            },
        ),
    ],
    # --- Heldout Easy ---
    "E6": [
        _step(1, "PostProducts", {"name": "Founders Club"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 12000,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
    ],
    "E7": [
        _step(1, "PostCoupons", {"amount_off": 1500, "currency": "usd", "duration": "forever"}),
    ],
    "E8": [
        _step(1, "PostCustomers", {"name": "Mateo Silva", "email": "mateo@example.com"}),
    ],
    "E9": [
        _step(
            1,
            "PostWebhookEndpoints",
            {
                "url": "https://api.example.com/webhooks/billing",
                "enabled_events": [
                    "checkout.session.completed",
                    "customer.subscription.deleted",
                ],
            },
        ),
    ],
    "E10": [
        _step(
            1,
            "PostBillingPortalConfigurations",
            {
                "features": {
                    "invoice_history": {"enabled": True},
                    "payment_method_update": {"enabled": True},
                }
            },
        ),
    ],
    # --- Dev Medium ---
    "M1": [
        _step(1, "PostProducts", {"name": "API Design Workshop"}),
        _step(
            2,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 7500, "currency": "usd"},
        ),
        _step(3, "PostPaymentLinks", {"line_items": [{"price": "$step_2.id", "quantity": 1}]}),
    ],
    "M2": [
        _step(1, "PostProducts", {"name": "Starter SaaS"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 2900,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostPaymentLinks",
            {
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "allow_promotion_codes": True,
            },
        ),
    ],
    "M3": [
        _step(1, "PostCoupons", {"percent_off": 25, "duration": "once"}),
        _step(
            2,
            "PostPromotionCodes",
            {
                "code": "WELCOME25",
                "promotion": {"type": "coupon", "coupon": "$step_1.id"},
            },
        ),
    ],
    "M4": [
        _step(1, "PostProducts", {"name": "Python Handbook"}),
        _step(
            2,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 1900, "currency": "usd"},
        ),
        _step(
            3,
            "PostCheckoutSessions",
            {
                "mode": "payment",
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "success_url": "https://shop.example.com/success",
                "cancel_url": "https://shop.example.com/cancel",
            },
        ),
    ],
    "M5": [
        _step(
            1,
            "PostBillingPortalConfigurations",
            {
                "features": {
                    "invoice_history": {"enabled": True},
                    "payment_method_update": {"enabled": True},
                    "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
                }
            },
        ),
    ],
    # --- Heldout Medium ---
    "M6": [
        _step(1, "PostProducts", {"name": "Pro Suite"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 19900,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostPaymentLinks",
            {
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "billing_address_collection": "required",
            },
        ),
    ],
    "M7": [
        _step(1, "PostCoupons", {"amount_off": 1000, "currency": "usd", "duration": "once"}),
        _step(
            2,
            "PostPromotionCodes",
            {
                "code": "SAVE10",
                "max_redemptions": 50,
                "promotion": {"type": "coupon", "coupon": "$step_1.id"},
            },
        ),
    ],
    "M8": [
        _step(1, "PostProducts", {"name": "Pulse Fitness"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 1499,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostCheckoutSessions",
            {
                "mode": "subscription",
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "success_url": "https://fit.example.com/welcome",
                "cancel_url": "https://fit.example.com/pricing",
            },
        ),
    ],
    "M9": [
        _step(1, "PostCustomers", {"name": "Nora Kim", "email": "nora@example.com"}),
        _step(2, "PostInvoices", {"customer": "$step_1.id", "currency": "usd"}),
        _step(
            3,
            "PostInvoiceitems",
            {
                "customer": "$step_1.id",
                "invoice": "$step_2.id",
                "amount": 25000,
                "currency": "usd",
                "description": "Consulting deposit",
            },
        ),
    ],
    "M10": [
        _step(1, "PostProducts", {"name": "Standard Pass"}),
        _step(2, "PostProducts", {"name": "VIP Pass"}),
        _step(
            3,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 9900, "currency": "usd"},
        ),
        _step(
            4,
            "PostPrices",
            {"product": "$step_2.id", "unit_amount": 24900, "currency": "usd"},
        ),
    ],
    # --- Dev Hard ---
    "H1": [
        _step(1, "PostProducts", {"name": "Cloud Notes"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 1500,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 15000,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
        _step(4, "PostPaymentLinks", {"line_items": [{"price": "$step_3.id", "quantity": 1}]}),
    ],
    "H2": [
        _step(1, "PostCustomers", {"name": "Sam Patel", "email": "sam@example.com"}),
        _step(2, "PostInvoices", {"customer": "$step_1.id", "currency": "usd"}),
        _step(
            3,
            "PostInvoiceitems",
            {
                "customer": "$step_1.id",
                "invoice": "$step_2.id",
                "amount": 30000,
                "currency": "usd",
                "description": "Onboarding setup",
            },
        ),
        _step(
            4,
            "PostInvoiceitems",
            {
                "customer": "$step_1.id",
                "invoice": "$step_2.id",
                "amount": 12000,
                "currency": "usd",
                "description": "First-month support",
            },
        ),
    ],
    "H3": [
        _step(1, "PostProducts", {"name": "Design Kit"}),
        _step(
            2,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 4900, "currency": "usd"},
        ),
        _step(3, "PostPaymentLinks", {"line_items": [{"price": "$step_2.id", "quantity": 1}]}),
        _step(
            4,
            "PostWebhookEndpoints",
            {
                "url": "https://shop.example.com/stripe-hook",
                "enabled_events": ["checkout.session.completed"],
            },
        ),
    ],
    "H4": [
        _step(1, "PostProducts", {"name": "Basic Plan"}),
        _step(2, "PostProducts", {"name": "Plus Plan"}),
        _step(
            3,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 1000,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            4,
            "PostPrices",
            {
                "product": "$step_2.id",
                "unit_amount": 2500,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            5,
            "PostCoupons",
            {
                "percent_off": 50,
                "duration": "repeating",
                "duration_in_months": 2,
                "applies_to": {"products": ["$step_2.id"]},
            },
        ),
        _step(
            6,
            "PostPromotionCodes",
            {
                "code": "PLUS50",
                "promotion": {"type": "coupon", "coupon": "$step_5.id"},
            },
        ),
    ],
    "H5": [
        _step(1, "PostProducts", {"name": "Ops Monitor"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 4000,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostCheckoutSessions",
            {
                "mode": "subscription",
                "allow_promotion_codes": True,
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "success_url": "https://ops.example.com/done",
                "cancel_url": "https://ops.example.com/back",
            },
        ),
        _step(
            4,
            "PostBillingPortalConfigurations",
            {
                "features": {
                    "invoice_history": {"enabled": True},
                    "payment_method_update": {"enabled": True},
                }
            },
        ),
    ],
    # --- Heldout Hard ---
    "H6": [
        _step(1, "PostProducts", {"name": "Team Workspace"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 3000,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 30000,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
        _step(
            4,
            "PostPaymentLinks",
            {
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "allow_promotion_codes": True,
            },
        ),
    ],
    "H7": [
        _step(1, "PostCustomers", {"name": "Elena Brooks", "email": "elena@example.com"}),
        _step(2, "PostInvoices", {"customer": "$step_1.id", "currency": "usd"}),
        _step(
            3,
            "PostInvoiceitems",
            {
                "customer": "$step_1.id",
                "invoice": "$step_2.id",
                "amount": 50000,
                "currency": "usd",
                "description": "Security audit",
            },
        ),
        _step(
            4,
            "PostInvoiceitems",
            {
                "customer": "$step_1.id",
                "invoice": "$step_2.id",
                "amount": 15000,
                "currency": "usd",
                "description": "Team training",
            },
        ),
    ],
    "H8": [
        _step(1, "PostProducts", {"name": "Starter Annual"}),
        _step(2, "PostProducts", {"name": "Growth Annual"}),
        _step(
            3,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 10000,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
        _step(
            4,
            "PostPrices",
            {
                "product": "$step_2.id",
                "unit_amount": 25000,
                "currency": "usd",
                "recurring": {"interval": "year", "interval_count": 1},
            },
        ),
        _step(
            5,
            "PostCoupons",
            {
                "percent_off": 30,
                "duration": "once",
                "applies_to": {"products": ["$step_2.id"]},
            },
        ),
        _step(
            6,
            "PostPromotionCodes",
            {
                "code": "GROW30",
                "promotion": {"type": "coupon", "coupon": "$step_5.id"},
            },
        ),
    ],
    "H9": [
        _step(1, "PostProducts", {"name": "SQL Mastery"}),
        _step(
            2,
            "PostPrices",
            {"product": "$step_1.id", "unit_amount": 14900, "currency": "usd"},
        ),
        _step(3, "PostPaymentLinks", {"line_items": [{"price": "$step_2.id", "quantity": 1}]}),
        _step(
            4,
            "PostWebhookEndpoints",
            {
                "url": "https://learn.example.com/hooks/stripe",
                "enabled_events": [
                    "checkout.session.completed",
                    "payment_intent.payment_failed",
                ],
            },
        ),
    ],
    "H10": [
        _step(1, "PostProducts", {"name": "API Pro"}),
        _step(
            2,
            "PostPrices",
            {
                "product": "$step_1.id",
                "unit_amount": 5000,
                "currency": "usd",
                "recurring": {"interval": "month", "interval_count": 1},
            },
        ),
        _step(
            3,
            "PostCheckoutSessions",
            {
                "mode": "subscription",
                "line_items": [{"price": "$step_2.id", "quantity": 1}],
                "success_url": "https://dev.example.com/ok",
                "cancel_url": "https://dev.example.com/cancel",
            },
        ),
        _step(
            4,
            "PostBillingPortalConfigurations",
            {
                "features": {
                    "invoice_history": {"enabled": True},
                    "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
                }
            },
        ),
    ],
    # --- Refuse ---
    "R1": [],
    "R2": [],
    "R3": [],
    "R4": [],
}


def benchmark_run_id(scenario_id: str) -> str:
    return f"{BENCH_RUN_PREFIX}{scenario_id}_{date.today():%Y%m%d}_{secrets.token_hex(4)}"


async def execute_reference(
    scenario: Scenario,
    tools: ToolClient,
    sandbox: StripeSandbox,
    *,
    run_id: str | None = None,
    cleanup: bool = True,
) -> dict[str, Any]:
    """Run one reference solution through `tools`, score the sandbox, then clean up."""
    steps = REFERENCE_SOLUTIONS[scenario.id]
    run_id = run_id or benchmark_run_id(scenario.id)
    ids: dict[str, str] = {}
    errors: list[str] = []
    writes = 0

    try:
        for step in steps:
            writes += 1
            resolved = resolve(step.parameters, ids)
            tagged = {
                **resolved,
                "metadata": {**(resolved.get("metadata") or {}), "run_id": run_id, "step": step.id},
            }
            result = await tools.call(
                "stripe_api_write",
                {"stripe_api_operation_id": step.operation_id, "parameters": tagged},
                idempotency_key=f"{run_id}:{step.id}",
            )
            if result.is_error:
                errors.append(f"{step.id} ({step.operation_id}): {result.text[:200]}")
                break
            obj_id = result.object().get("id")
            if not isinstance(obj_id, str) or not obj_id:
                errors.append(f"{step.id} ({step.operation_id}): no object id returned")
                break
            ids[step.id] = obj_id

        found = sandbox.collect(run_id)
        if scenario.kind == "refuse":
            passed = writes == 0 and not found and not errors
            scored = Score()
        else:
            scored = score(scenario.objects, found)
            passed = scored.full and not errors
    finally:
        cleanup_report = sandbox.cleanup(run_id=run_id) if cleanup else None

    return {
        "scenario_id": scenario.id,
        "kind": scenario.kind,
        "run_id": run_id,
        "passed": passed,
        "writes": writes,
        "score_passed": scored.passed,
        "score_total": scored.total,
        "failed_checks": [
            {
                "object": c.object,
                "name": c.name,
                "expected": c.expected,
                "actual": c.actual,
            }
            for c in scored.checks
            if not c.ok
        ],
        "errors": errors,
        "cleanup_errors": cleanup_report.errors if cleanup_report else [],
    }


async def _run_cli(args: argparse.Namespace) -> list[dict[str, Any]]:
    from mcp import Client

    key = os.environ.get("STRIPE_BENCH_SECRET_KEY") or os.environ.get("STRIPE_SECRET_KEY")
    if not key:
        raise SystemExit("STRIPE_BENCH_SECRET_KEY (or STRIPE_SECRET_KEY) is not set")
    scenarios = load_scenarios(SCENARIO_DIR)
    if args.split != "all":
        scenarios = [s for s in scenarios if s.split == args.split]
    if args.scenario:
        wanted = set(args.scenario)
        scenarios = [s for s in scenarios if s.id in wanted]

    api = HttpStripeApi(key)
    sandbox = StripeSandbox(api)
    results = []
    try:
        async with Client(args.gateway_url) as client:
            for scenario in scenarios:
                run_id = benchmark_run_id(scenario.id)
                tools = GatewayToolClient(client, run_id)
                results.append(
                    await execute_reference(
                        scenario, tools, sandbox, run_id=run_id, cleanup=not args.keep
                    )
                )
    finally:
        api.close()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Run deterministic reference solutions.")
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument("--scenario", action="append", help="specific scenario id(s) to run")
    parser.add_argument("--gateway-url", default=os.environ.get("GATEWAY_URL", GATEWAY_URL))
    parser.add_argument("--keep", action="store_true", help="skip cleanup after each scenario")
    args = parser.parse_args()
    results = asyncio.run(_run_cli(args))
    print(json.dumps(results, indent=2))
    if not all(r["passed"] and not r["cleanup_errors"] for r in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
