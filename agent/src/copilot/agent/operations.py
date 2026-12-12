"""Look up Stripe API operations and keep what the model sees about them small.

The details of one operation can be 70 KB, most of it parameters a plan never
touches. They are fetched once, stored on disk, and cut down to the required
parameters plus the ones a plan asks for before any of it reaches a model.
"""

import json
import re
from pathlib import Path
from typing import Any

from copilot.agent.tools import ToolClient
from copilot.ingest.download import REPO_ROOT

CACHE_DIR = REPO_ROOT / "data" / "stripe_mcp" / "cache"
_OPERATION_ID = re.compile(r"[A-Za-z0-9]+")
DESCRIPTION_LIMIT = 160
MAX_DEPTH = 3


class OperationError(RuntimeError):
    pass


class Operations:
    def __init__(self, tools: ToolClient, cache_dir: Path = CACHE_DIR) -> None:
        self._tools = tools
        self._dir = cache_dir

    async def search(self, intent: str, resource: str, limit: int = 3) -> list[dict]:
        # Stripe's operation search expects words ("checkout session"), not snake_case
        # ("checkout_session"), which returns empty or unrelated results.
        normalized = re.sub(r"[_-]+", " ", resource).strip()
        result = await self._tools.call(
            "stripe_api_search", {"intent": intent, "resource": normalized, "limit": limit}
        )
        if result.is_error:
            raise OperationError(f"operation search failed: {result.text[:200]}")
        found = result.object().get("data") or []
        return [
            {key: item.get(key) for key in ("id", "method", "path", "summary")}
            for item in found
            if isinstance(item, dict) and _OPERATION_ID.fullmatch(str(item.get("id", "")))
        ]

    async def details(self, operation_id: str) -> dict:
        if not _OPERATION_ID.fullmatch(operation_id):
            raise OperationError(f"invalid operation id {operation_id!r}")
        path = self._dir / "details" / f"{operation_id}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        result = await self._tools.call(
            "stripe_api_details", {"stripe_api_operation_id": operation_id}
        )
        details = result.object()
        if result.is_error or "parameters" not in details:
            raise OperationError(f"no details for operation {operation_id!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(details), encoding="utf-8")
        return details


def body_parameters(details: dict) -> dict[str, dict]:
    parameters = details.get("parameters") or {}
    return {**(parameters.get("path") or {}), **(parameters.get("body") or {})}


def parameter_names(details: dict) -> list[dict]:
    """Top-level parameter names with type and whether they are required. No descriptions."""
    return [
        {"name": name, "type": spec.get("type"), "required": bool(spec.get("required"))}
        for name, spec in body_parameters(details).items()
    ]


def required_names(details: dict) -> set[str]:
    return {name for name, spec in body_parameters(details).items() if spec.get("required")}


def _unknown(value: Any, spec: Any, where: str) -> list[str]:
    if not isinstance(spec, dict):
        return []
    if isinstance(value, list):
        found: list[str] = []
        for item in value:
            found += _unknown(item, spec.get("items"), f"{where}[]")
        return found
    properties = spec.get("properties")
    # an object with no listed properties, such as metadata, takes any keys
    if not isinstance(value, dict) or not isinstance(properties, dict) or not properties:
        return []
    found = []
    for name, item in value.items():
        if name not in properties:
            found.append(f"{where}.{name}")
        else:
            found += _unknown(item, properties[name], f"{where}.{name}")
    return found


def unknown_parameters(details: dict, parameters: dict) -> list[str]:
    """Parameters the operation does not accept, as dotted names, at any depth."""
    accepted = body_parameters(details)
    found = []
    for name, value in parameters.items():
        if name not in accepted:
            found.append(name)
        else:
            found += _unknown(value, accepted[name], name)
    return sorted(set(found))


def _trim(spec: Any, depth: int) -> Any:
    if not isinstance(spec, dict):
        return spec
    kept: dict[str, Any] = {}
    for key in ("type", "required", "enum"):
        if key in spec:
            kept[key] = spec[key]
    if spec.get("description"):
        kept["description"] = spec["description"][:DESCRIPTION_LIMIT]
    properties = spec.get("properties")
    if isinstance(properties, dict):
        if depth >= MAX_DEPTH:
            kept["properties"] = sorted(properties)  # names only below this depth
        else:
            kept["properties"] = {
                name: _trim(child, depth + 1) for name, child in properties.items()
            }
    if "items" in spec:
        kept["items"] = _trim(spec["items"], depth)
    return kept


def trim_details(details: dict, wanted: set[str]) -> dict:
    """Required parameters and the wanted ones in some detail; every other one by name."""
    parameters = body_parameters(details)
    keep = {name for name, spec in parameters.items() if spec.get("required")} | wanted
    return {
        "id": details.get("id"),
        "method": details.get("method"),
        "path": details.get("path"),
        "summary": details.get("summary"),
        "parameters": {name: _trim(spec, 1) for name, spec in parameters.items() if name in keep},
        "other_parameters": sorted(set(parameters) - keep),
    }
