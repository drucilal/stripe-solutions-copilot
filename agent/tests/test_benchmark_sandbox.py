"""Tests for sandbox object collection and tag-scoped cleanup."""

import pytest

from copilot.evals.benchmark.sandbox import HttpStripeApi, StripeSandbox


class FakeStripeApi:
    def __init__(self, lists: dict[str, list[dict]], extras: dict[str, dict] | None = None):
        self.lists = lists
        self.extras = extras or {}
        self.calls: list[tuple[str, str, dict | None]] = []
        self.fail_delete: set[str] = set()

    def get(self, path: str, params: dict | None = None) -> tuple[int, dict]:
        self.calls.append(("GET", path, params))
        if path in self.extras:
            return 200, self.extras[path]
        items = self.lists.get(path, [])
        return 200, {"object": "list", "data": items, "has_more": False}

    def post(self, path: str, data: dict | None = None) -> tuple[int, dict]:
        self.calls.append(("POST", path, data))
        return 200, {"id": path.rsplit("/", 1)[-1]}

    def delete(self, path: str) -> tuple[int, dict]:
        self.calls.append(("DELETE", path, None))
        if path in self.fail_delete:
            return 400, {"error": {"message": "product has prices"}}
        return 200, {"deleted": True}


def test_http_stripe_api_refuses_live_keys():
    with pytest.raises(ValueError, match="test-mode"):
        HttpStripeApi("sk_live_secret")


def test_collect_filters_strictly_by_run_id_and_enriches():
    run_id = "run_bench_H4_1"
    other = "run_manual_999"
    api = FakeStripeApi(
        lists={
            "/v1/products": [
                {"id": "prod_1", "name": "Plus", "metadata": {"run_id": run_id}},
                {"id": "prod_other", "name": "Untouched", "metadata": {"run_id": other}},
                {"id": "prod_untagged", "name": "Manual"},
            ],
            "/v1/payment_links": [
                {"id": "plink_1", "active": True, "metadata": {"run_id": run_id}},
            ],
            "/v1/promotion_codes": [
                {
                    "id": "promo_1",
                    "code": "PLUS50",
                    "active": True,
                    "promotion": {"type": "coupon", "coupon": "cpn_1"},
                    "metadata": {"run_id": run_id},
                }
            ],
            "/v1/checkout/sessions": [
                {"id": "cs_1", "mode": "payment", "metadata": {"run_id": run_id}},
            ],
        },
        extras={
            "/v1/payment_links/plink_1/line_items": {
                "data": [{"price": {"id": "price_1"}, "quantity": 1}]
            },
            "/v1/checkout/sessions/cs_1/line_items": {
                "data": [{"price": {"id": "price_2"}, "quantity": 1}]
            },
        },
    )

    found = StripeSandbox(api).collect(run_id)
    assert set(found) == {"product", "payment_link", "promotion_code", "checkout_session"}
    assert [p["id"] for p in found["product"]] == ["prod_1"]
    assert found["payment_link"][0]["line_items"] == [{"price": {"id": "price_1"}, "quantity": 1}]
    assert found["checkout_session"][0]["line_items"] == [
        {"price": {"id": "price_2"}, "quantity": 1}
    ]
    assert found["promotion_code"][0]["coupon"] == "cpn_1"


def test_cleanup_touches_only_matching_benchmark_objects_in_order():
    run_id = "run_bench_H2_1"
    api = FakeStripeApi(
        lists={
            "/v1/checkout/sessions": [
                {"id": "cs_open", "status": "open", "metadata": {"run_id": run_id}},
                {"id": "cs_done", "status": "expired", "metadata": {"run_id": run_id}},
            ],
            "/v1/payment_links": [
                {"id": "plink_1", "active": True, "metadata": {"run_id": run_id}},
                {"id": "plink_manual", "active": True, "metadata": {"run_id": "run_2026_manual"}},
            ],
            "/v1/invoices": [
                {"id": "in_draft", "status": "draft", "metadata": {"run_id": run_id}},
            ],
            "/v1/products": [
                {"id": "prod_1", "active": True, "metadata": {"run_id": run_id}},
                {"id": "prod_untagged", "active": True},
            ],
            "/v1/customers": [
                {"id": "cus_1", "metadata": {"run_id": run_id}},
            ],
        }
    )
    api.fail_delete.add("/v1/products/prod_1")

    report = StripeSandbox(api).cleanup(run_id=run_id)
    assert report.errors == []
    assert [c["id"] for c in report.cleaned] == [
        "cs_open",
        "plink_1",
        "in_draft",
        "prod_1",
        "cus_1",
    ]
    # Product deletion fell back to archiving active=false
    assert next(c for c in report.cleaned if c["id"] == "prod_1")["action"] == "archive"
    assert [s["id"] for s in report.skipped] == ["cs_done"]

    # Manual and untagged objects were never mutated
    mutated_paths = [path for verb, path, _ in api.calls if verb in ("POST", "DELETE")]
    assert not any("plink_manual" in p or "prod_untagged" in p for p in mutated_paths)


def test_cleanup_refuses_non_benchmark_run_id():
    api = FakeStripeApi(lists={})
    with pytest.raises(ValueError, match="run_bench_"):
        StripeSandbox(api).cleanup(run_id="run_20261212_manual")


def test_cleanup_dry_run_makes_no_mutations():
    api = FakeStripeApi(
        lists={
            "/v1/coupons": [{"id": "cpn_1", "metadata": {"run_id": "run_bench_E3_1"}}],
        }
    )
    report = StripeSandbox(api).cleanup(all_bench=True, dry_run=True)
    assert len(report.cleaned) == 1
    assert report.cleaned[0]["action"].startswith("dry_run:")
    assert all(verb == "GET" for verb, _, _ in api.calls)


def test_cleanup_skips_default_portal_configuration():
    run_id = "run_bench_H5_1"
    api = FakeStripeApi(
        lists={
            "/v1/billing_portal/configurations": [
                {
                    "id": "bpc_default",
                    "active": True,
                    "is_default": True,
                    "metadata": {"run_id": run_id},
                },
                {
                    "id": "bpc_extra",
                    "active": True,
                    "is_default": False,
                    "metadata": {"run_id": run_id},
                },
            ]
        }
    )
    report = StripeSandbox(api).cleanup(run_id=run_id)
    assert report.errors == []
    assert [s["id"] for s in report.skipped] == ["bpc_default"]
    assert [c["id"] for c in report.cleaned] == ["bpc_extra"]
