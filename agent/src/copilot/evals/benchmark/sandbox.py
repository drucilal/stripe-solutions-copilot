"""Collect benchmark-tagged objects from a Stripe sandbox and clean them up safely.

Every benchmark object carries `metadata.run_id` starting with `run_bench_`.
Collection reads directly from Stripe's REST API (never through the agent or MCP
server) so grading is independent of what the agent thinks it created. Cleanup
refuses to touch any object whose `metadata.run_id` does not match the requested
run id (or the `run_bench_` prefix when sweeping leftover benchmark runs).
"""

import argparse
import json
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

BENCH_RUN_PREFIX = "run_bench_"

# Object types scored by checks.py and their Stripe list endpoints.
LIST_ENDPOINTS: dict[str, str] = {
    "product": "/v1/products",
    "price": "/v1/prices",
    "payment_link": "/v1/payment_links",
    "coupon": "/v1/coupons",
    "promotion_code": "/v1/promotion_codes",
    "customer": "/v1/customers",
    "checkout_session": "/v1/checkout/sessions",
    "invoice": "/v1/invoices",
    "webhook_endpoint": "/v1/webhook_endpoints",
    "portal_configuration": "/v1/billing_portal/configurations",
}

# Dependency-safe teardown order (children and links before products and customers).
CLEANUP_ORDER: tuple[str, ...] = (
    "checkout_session",
    "payment_link",
    "promotion_code",
    "invoice",
    "invoiceitem",
    "webhook_endpoint",
    "portal_configuration",
    "coupon",
    "price",
    "product",
    "customer",
)

CLEANUP_ENDPOINTS: dict[str, str] = {
    **LIST_ENDPOINTS,
    "invoiceitem": "/v1/invoiceitems",
}


class StripeApi(Protocol):
    def get(self, path: str, params: dict[str, Any] | None = None) -> tuple[int, dict]: ...

    def post(self, path: str, data: dict[str, Any] | None = None) -> tuple[int, dict]: ...

    def delete(self, path: str) -> tuple[int, dict]: ...


class HttpStripeApi:
    """Direct REST client for a Stripe sandbox, refusing non-test keys."""

    def __init__(self, secret_key: str, *, base_url: str = "https://api.stripe.com") -> None:
        if not secret_key.startswith(("sk_test_", "rk_test_")):
            raise ValueError("sandbox operations require a test-mode key (sk_test_ or rk_test_)")
        self._client = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {secret_key}"},
            timeout=30,
        )

    def close(self) -> None:
        self._client.close()

    def _json(self, response: httpx.Response) -> tuple[int, dict]:
        try:
            body = response.json()
        except ValueError:
            body = {}
        return response.status_code, body if isinstance(body, dict) else {}

    def get(self, path: str, params: dict[str, Any] | None = None) -> tuple[int, dict]:
        return self._json(self._client.get(path, params=params))

    def post(self, path: str, data: dict[str, Any] | None = None) -> tuple[int, dict]:
        return self._json(self._client.post(path, data=data))

    def delete(self, path: str) -> tuple[int, dict]:
        return self._json(self._client.delete(path))


def _run_id_of(obj: dict) -> str | None:
    metadata = obj.get("metadata")
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("run_id")
    return value if isinstance(value, str) else None


def _matches_tag(obj: dict, *, run_id: str | None = None, all_bench: bool = False) -> bool:
    tag = _run_id_of(obj)
    if not tag:
        return False
    if run_id is not None:
        return tag == run_id
    if all_bench:
        return tag.startswith(BENCH_RUN_PREFIX)
    return False


def _list_all(
    api: StripeApi, path: str, extra_params: dict[str, Any] | None = None, *, max_pages: int = 20
) -> list[dict]:
    items: list[dict] = []
    starting_after: str | None = None
    for _ in range(max_pages):
        params: dict[str, Any] = {"limit": 100, **(extra_params or {})}
        if starting_after:
            params["starting_after"] = starting_after
        status, body = api.get(path, params=params)
        if status != 200:
            raise RuntimeError(f"GET {path} failed with HTTP {status}: {body}")
        page = body.get("data") or []
        items.extend(item for item in page if isinstance(item, dict))
        if not body.get("has_more") or not page:
            break
        last_id = page[-1].get("id")
        if not isinstance(last_id, str):
            break
        starting_after = last_id
    return items


def _enrich(api: StripeApi, kind: str, obj: dict) -> dict:
    """Attach nested lists or normalized fields that Stripe omits from list responses."""
    enriched = dict(obj)
    obj_id = enriched.get("id")
    if not isinstance(obj_id, str):
        return enriched

    if kind == "payment_link":
        status, body = api.get(f"/v1/payment_links/{obj_id}/line_items", params={"limit": 100})
        if status == 200 and isinstance(body.get("data"), list):
            enriched["line_items"] = body["data"]
    elif kind == "checkout_session":
        status, body = api.get(f"/v1/checkout/sessions/{obj_id}/line_items", params={"limit": 100})
        if status == 200 and isinstance(body.get("data"), list):
            enriched["line_items"] = body["data"]
    elif kind == "coupon" and "applies_to" not in enriched:
        status, body = api.get(f"/v1/coupons/{obj_id}", params={"expand[]": "applies_to"})
        if status == 200 and "applies_to" in body:
            enriched["applies_to"] = body["applies_to"]
    elif kind == "promotion_code" and "coupon" not in enriched:
        promotion = enriched.get("promotion")
        if isinstance(promotion, dict) and promotion.get("coupon"):
            enriched["coupon"] = promotion["coupon"]
    elif kind == "invoice":
        lines = enriched.get("lines")
        if not isinstance(lines, dict) or lines.get("has_more"):
            status, body = api.get(f"/v1/invoices/{obj_id}/lines", params={"limit": 100})
            if status == 200 and isinstance(body.get("data"), list):
                enriched["lines"] = body["data"]
    return enriched


@dataclass
class CleanupReport:
    cleaned: list[dict[str, str]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)


class StripeSandbox:
    """Collects objects for one benchmark run and cleans up tagged benchmark objects."""

    def __init__(self, api: StripeApi) -> None:
        self._api = api

    def collect(self, run_id: str) -> dict[str, list[dict]]:
        if not run_id.startswith("run_"):
            raise ValueError(f"run_id must start with 'run_', got {run_id!r}")
        found: dict[str, list[dict]] = {}
        for kind, path in LIST_ENDPOINTS.items():
            extra = {"expand[]": "data.applies_to"} if kind == "coupon" else None
            matched = [
                _enrich(self._api, kind, item)
                for item in _list_all(self._api, path, extra)
                if _matches_tag(item, run_id=run_id)
            ]
            if matched:
                found[kind] = matched
        return found

    def cleanup(
        self,
        *,
        run_id: str | None = None,
        all_bench: bool = False,
        dry_run: bool = False,
    ) -> CleanupReport:
        if (run_id is None) == (not all_bench):
            raise ValueError("specify either run_id or all_bench=True")
        if run_id is not None and not run_id.startswith(BENCH_RUN_PREFIX):
            raise ValueError(
                f"cleanup only touches runs starting with {BENCH_RUN_PREFIX!r}, got {run_id!r}"
            )

        report = CleanupReport()
        for kind in CLEANUP_ORDER:
            path = CLEANUP_ENDPOINTS[kind]
            items = [
                item
                for item in _list_all(self._api, path)
                if _matches_tag(item, run_id=run_id, all_bench=all_bench)
            ]
            for item in items:
                obj_id = item.get("id")
                if not isinstance(obj_id, str):
                    continue
                self._teardown_one(kind, obj_id, item, dry_run=dry_run, report=report)
        return report

    def _teardown_one(
        self,
        kind: str,
        obj_id: str,
        item: dict,
        *,
        dry_run: bool,
        report: CleanupReport,
    ) -> None:
        # Already inactive or terminal objects are skipped cleanly.
        if kind in ("payment_link", "promotion_code", "portal_configuration", "price"):
            if item.get("active") is False:
                report.skipped.append({"type": kind, "id": obj_id, "reason": "already inactive"})
                return
            if kind == "portal_configuration" and item.get("is_default") is True:
                report.skipped.append(
                    {"type": kind, "id": obj_id, "reason": "default portal configuration"}
                )
                return
            action = ("post", f"{CLEANUP_ENDPOINTS[kind]}/{obj_id}", {"active": "false"})
        elif kind == "checkout_session":
            if item.get("status") != "open":
                report.skipped.append(
                    {"type": kind, "id": obj_id, "reason": f"status={item.get('status')}"}
                )
                return
            action = ("post", f"/v1/checkout/sessions/{obj_id}/expire", None)
        elif kind == "invoice":
            if item.get("status") != "draft":
                report.skipped.append(
                    {"type": kind, "id": obj_id, "reason": f"status={item.get('status')}"}
                )
                return
            action = ("delete", f"/v1/invoices/{obj_id}", None)
        elif kind in ("invoiceitem", "webhook_endpoint", "coupon", "customer"):
            action = ("delete", f"{CLEANUP_ENDPOINTS[kind]}/{obj_id}", None)
        elif kind == "product":
            action = ("delete_or_archive", f"/v1/products/{obj_id}", None)
        else:
            return

        if dry_run:
            report.cleaned.append({"type": kind, "id": obj_id, "action": f"dry_run:{action[0]}"})
            return

        verb, target, data = action
        if verb == "delete_or_archive":
            status, body = self._api.delete(target)
            if status in (200, 204):
                report.cleaned.append({"type": kind, "id": obj_id, "action": "delete"})
                return
            if item.get("active") is False:
                report.skipped.append({"type": kind, "id": obj_id, "reason": "already inactive"})
                return
            status, body = self._api.post(target, {"active": "false"})
            if status == 200:
                report.cleaned.append({"type": kind, "id": obj_id, "action": "archive"})
            else:
                report.errors.append({"type": kind, "id": obj_id, "status": status, "body": body})
            return

        status, body = (
            self._api.delete(target) if verb == "delete" else self._api.post(target, data)
        )
        if status in (200, 204):
            report.cleaned.append({"type": kind, "id": obj_id, "action": verb})
        else:
            report.errors.append({"type": kind, "id": obj_id, "status": status, "body": body})


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean up benchmark-tagged objects in sandbox.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--run-id", help="exact benchmark run_id (must start with run_bench_)")
    group.add_argument("--all-bench", action="store_true", help="all run_bench_* objects")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--key-env", default="STRIPE_BENCH_SECRET_KEY")
    args = parser.parse_args()

    key = os.environ.get(args.key_env)
    if not key:
        raise SystemExit(f"{args.key_env} is not set")
    api = HttpStripeApi(key)
    try:
        report = StripeSandbox(api).cleanup(
            run_id=args.run_id, all_bench=args.all_bench, dry_run=args.dry_run
        )
    finally:
        api.close()
    print(
        json.dumps(
            {
                "cleaned": report.cleaned,
                "skipped": report.skipped,
                "errors": report.errors,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
