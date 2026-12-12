"""Run the gateway as a local MCP server in front of one upstream MCP server.

    uv run --env-file ../.env python -m policy_gateway \\
        --policy policies/stripe-sandbox.yaml \\
        --upstream-url https://mcp.stripe.com \\
        --upstream-token-env STRIPE_AGENT_API_KEY

Approval prompts appear in the terminal this command runs in, so run it in a
terminal of its own. Clients connect to http://127.0.0.1:<port>/mcp.
"""

import argparse
import os
import sys
from pathlib import Path

import anyio
import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from policy_gateway.approval import Approver, TerminalApprover
from policy_gateway.audit import InMemoryAuditSink, PostgresAuditSink
from policy_gateway.gateway import ClientUpstream, Gateway
from policy_gateway.policy import load_policy
from policy_gateway.scoped import ScopedApprover, is_sandbox_key, load_scopes
from policy_gateway.server import build_server


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="policy_gateway", description=__doc__.split("\n")[0])
    parser.add_argument("--policy", type=Path, required=True, help="policy YAML file")
    parser.add_argument("--upstream-url", required=True, help="URL of the upstream MCP server")
    parser.add_argument(
        "--upstream-token-env",
        help="name of the environment variable holding the upstream bearer token",
    )
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--approval-timeout", type=float, default=120.0, help="seconds")
    parser.add_argument(
        "--allow-writes-without-key",
        action="store_true",
        help="do not require an idempotency key on writes",
    )
    parser.add_argument(
        "--no-database",
        action="store_true",
        help="keep the audit log in memory instead of Postgres (for trying things out)",
    )
    parser.add_argument(
        "--benchmark-scopes",
        type=Path,
        help="scenario YAML file or directory for automatic scoped benchmark approval (sandbox only)",
    )
    return parser.parse_args(argv)


async def serve(args: argparse.Namespace) -> None:
    policy = load_policy(args.policy)
    headers = {}
    token = None
    if args.upstream_token_env:
        token = os.environ.get(args.upstream_token_env)
        if not token:
            sys.exit(f"{args.upstream_token_env} is not set")
        headers["Authorization"] = f"Bearer {token}"

    approver: Approver
    if args.benchmark_scopes is not None:
        if not is_sandbox_key(token):
            sys.exit(
                "--benchmark-scopes requires a test-mode upstream token (sk_test_ or rk_test_)"
            )
        scopes = load_scopes(args.benchmark_scopes)
        approver = ScopedApprover(scopes)
    else:
        approver = TerminalApprover(args.approval_timeout)

    if args.no_database:
        audit = InMemoryAuditSink()
    else:
        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            sys.exit("DATABASE_URL is not set (or pass --no-database)")
        audit = await PostgresAuditSink.connect(database_url)

    async with (
        httpx2.AsyncClient(headers=headers, timeout=60) as http,
        Client(streamable_http_client(args.upstream_url, http_client=http)) as client,
    ):
        gateway = Gateway(
            ClientUpstream(client),
            policy,
            approver,
            audit,
            approval_timeout=args.approval_timeout + 5,
            require_idempotency_key=not args.allow_writes_without_key,
        )
        visible = [tool.name for tool in await gateway.list_tools()]
        print(f"policy-gateway: {len(policy.rules)} rules, exposing {visible}", file=sys.stderr)
        app = build_server(gateway).streamable_http_app(host="127.0.0.1")
        config = uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning")
        print(f"policy-gateway: listening on http://127.0.0.1:{args.port}/mcp", file=sys.stderr)
        await uvicorn.Server(config).serve()


def main() -> None:
    anyio.run(serve, parse_args())


if __name__ == "__main__":
    main()
