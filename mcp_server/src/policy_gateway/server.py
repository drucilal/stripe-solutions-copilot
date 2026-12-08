"""Expose a Gateway as an MCP server."""

from mcp import types
from mcp.server.lowlevel import Server

from policy_gateway.gateway import Gateway

# A client may label its calls by sending these keys in the request's _meta.
RUN_ID_META = "policy-gateway/run-id"
IDEMPOTENCY_KEY_META = "policy-gateway/idempotency-key"
_LABEL_LIMIT = 200


def _label(meta, key: str) -> str | None:
    value = (meta or {}).get(key)
    return value if isinstance(value, str) and 0 < len(value) <= _LABEL_LIMIT else None


def build_server(gateway: Gateway, name: str = "policy-gateway") -> Server:
    async def on_list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=await gateway.list_tools())

    async def on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        return await gateway.call_tool(
            params.name,
            params.arguments,
            _label(ctx.meta, RUN_ID_META),
            _label(ctx.meta, IDEMPOTENCY_KEY_META),
        )

    return Server(name, on_list_tools=on_list_tools, on_call_tool=on_call_tool)
