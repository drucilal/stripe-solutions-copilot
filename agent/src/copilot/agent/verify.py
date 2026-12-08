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


def _compare(prefix: str, sent: Any, actual: Any, checks: list[dict]) -> None:
    """Every scalar that was sent must come back the same. Lists are not compared."""
    if isinstance(sent, dict):
        if isinstance(actual, dict):
            for key, value in sent.items():
                if key in actual:
                    _compare(f"{prefix}.{key}" if prefix else key, value, actual[key], checks)
        return
    if isinstance(sent, str | int | float | bool):
        checks.append({"name": prefix, "ok": sent == actual, "expected": sent, "actual": actual})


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
    _compare("", sent, body, checks)
    report["ok"] = all(check["ok"] for check in checks)
    return report
