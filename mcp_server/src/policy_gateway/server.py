"""Expose a Gateway as an MCP server."""

from mcp import types
from mcp.server.lowlevel import Server

from policy_gateway.gateway import Gateway

# A client may label its calls by sending this key in the request's _meta.
RUN_ID_META = "policy-gateway/run-id"
_RUN_ID_LIMIT = 200


def build_server(gateway: Gateway, name: str = "policy-gateway") -> Server:
    async def on_list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=await gateway.list_tools())

    async def on_call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        run_id = (ctx.meta or {}).get(RUN_ID_META)
        if not isinstance(run_id, str) or len(run_id) > _RUN_ID_LIMIT:
            run_id = None
        return await gateway.call_tool(params.name, params.arguments, run_id)

    return Server(name, on_list_tools=on_list_tools, on_call_tool=on_call_tool)
