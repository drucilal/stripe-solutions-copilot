"""Check created objects by reading them straight from Stripe's API.

This does not go through the gateway or the MCP server on purpose: it is an
independent look at what exists, using the sandbox secret key.
"""

import re
from typing import Any, Protocol

import httpx

_ID = re.compile(r"[A-Za-z0-9_]+")


class StripeReader(Protocol):
    def get(self, path: str) -> tuple[int, dict]: ...


class HttpStripeReader:
    def __init__(self, secret_key: str, *, base_url: str = "https://api.stripe.com") -> None:
        if not secret_key.startswith(("sk_test_", "rk_test_")):
            raise ValueError("verification only runs with a test-mode key")
        self._client = httpx.Client(
            base_url=base_url, headers={"Authorization": f"Bearer {secret_key}"}, timeout=30
        )

    def get(self, path: str) -> tuple[int, dict]:
        response = self._client.get(path)
        try:
            body = response.json()
        except ValueError:
            body = {}
        return response.status_code, body


def _check(name: str, sent: Any, actual: Any, checks: list[dict]) -> None:
    checks.append({"name": name, "ok": sent == actual, "expected": sent, "actual": actual})


def _compare(prefix: str, sent: Any, actual: Any, checks: list[dict], fetch_list=None) -> None:
    """Everything that was sent must come back the same, at any depth.

    Stripe returns a referenced object either as its id or, expanded, as the
    whole object, so an id that was sent also matches an object with that id.
    Keys Stripe does not echo back are skipped, except lists: a list that is
    not in the object is read from its own endpoint through `fetch_list`.
    """
    if isinstance(sent, dict):
        if not isinstance(actual, dict):
            _check(prefix, sent, actual, checks)
            return
        for key, value in sent.items():
            name = f"{prefix}.{key}" if prefix else key
            if key in actual:
                _compare(name, value, actual[key], checks)
            elif isinstance(value, list):
                items = fetch_list(key) if fetch_list else None
                if items is None:
                    _check(name, value, None, checks)
                else:
                    _compare(name, value, items, checks)
        return
    if isinstance(sent, list):
        if isinstance(actual, dict) and isinstance(actual.get("data"), list):
            actual = actual["data"]  # a Stripe list object
        if not isinstance(actual, list) or len(actual) != len(sent):
            count = len(actual) if isinstance(actual, list) else None
            checks.append({"name": f"{prefix}.length", "ok": False, "expected": len(sent),
                           "actual": count})  # fmt: skip
            return
        _check(f"{prefix}.length", len(sent), len(actual), checks)
        for index, (item, found) in enumerate(zip(sent, actual, strict=True)):
            _compare(f"{prefix}[{index}]", item, found, checks)
        return
    if isinstance(sent, str) and isinstance(actual, dict) and "id" in actual:
        actual = actual["id"]
    _check(prefix, sent, actual, checks)


def verify_object(reader: StripeReader, result: dict, run_id: str) -> dict:
    """`result` is one executed step: step id, operation path, object id and sent parameters."""
    object_id = result.get("object_id") or ""
    report = {"step": result["step"], "object_id": object_id, "found": False, "checks": []}
    if not _ID.fullmatch(object_id):
        return report
    status, body = reader.get(f"{result['path']}/{object_id}")
    if status != 200:
        report["checks"].append({"name": "exists", "ok": False, "expected": 200, "actual": status})
        return report
    report["found"] = True
    checks = report["checks"]
    checks.append(
        {"name": "id", "ok": body.get("id") == object_id, "expected": object_id,
         "actual": body.get("id")}
    )  # fmt: skip
    tagged = (body.get("metadata") or {}).get("run_id")
    checks.append({"name": "metadata.run_id", "ok": tagged == run_id, "expected": run_id,
                   "actual": tagged})  # fmt: skip
    sent = {k: v for k, v in result["parameters"].items() if k not in ("metadata", "expand")}

    def fetch_list(key: str) -> list | None:
        if not _ID.fullmatch(key):
            return None
        status, listing = reader.get(f"{result['path']}/{object_id}/{key}")
        data = listing.get("data") if status == 200 else None
        return data if isinstance(data, list) else None

    _compare("", sent, body, checks, fetch_list)
    report["ok"] = all(check["ok"] for check in checks)
    return report
