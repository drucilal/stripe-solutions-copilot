"""How the agent reaches tools. Everything goes through the policy gateway."""

import json
from dataclasses import dataclass
from typing import Any, Protocol

RUN_ID_META = "policy-gateway/run-id"
IDEMPOTENCY_KEY_META = "policy-gateway/idempotency-key"


@dataclass(frozen=True)
class ToolResult:
    is_error: bool
    text: str
    data: Any = None

    def object(self) -> dict:
        """The result as a JSON object, from the structured part or the text."""
        if isinstance(self.data, dict):
            return self.data
        try:
            parsed = json.loads(self.text)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}


class ToolClient(Protocol):
    async def call(
        self, name: str, arguments: dict[str, Any], *, idempotency_key: str | None = None
    ) -> ToolResult: ...


class GatewayToolClient:
    """Calls tools on the gateway over an open MCP client, labelled with the run id."""

    def __init__(self, client, run_id: str) -> None:
        self._client = client
        self.run_id = run_id

    async def call(
        self, name: str, arguments: dict[str, Any], *, idempotency_key: str | None = None
    ) -> ToolResult:
        meta = {RUN_ID_META: self.run_id}
        if idempotency_key:
            meta[IDEMPOTENCY_KEY_META] = idempotency_key
        result = await self._client.call_tool(name, arguments, meta=meta)
        text = "\n".join(block.text for block in result.content if hasattr(block, "text"))
        return ToolResult(bool(result.is_error), text, result.structured_content)
