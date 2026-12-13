"""Run the agent on one scenario. The policy gateway must already be running.

From agent/:

    uv run --env-file ../.env python -m copilot.agent.run "A shop wants to ..." [--execute]

Without --execute the run stops after the plan and nothing is written to Stripe.
"""

import argparse
import asyncio
import json
import os

from copilot.agent.graph import Deps, build_graph
from copilot.agent.operations import Operations
from copilot.agent.retrievers import LocalDocsRetriever, StripeDocsRetriever
from copilot.agent.tools import GatewayToolClient
from copilot.agent.verify import HttpStripeReader
from copilot.config import load_settings
from copilot.llm import DEV_MODEL, PRICES, build_model, record_calls

GATEWAY_URL = "http://127.0.0.1:8765/mcp"


async def run(args: argparse.Namespace) -> dict:
    from mcp import Client

    from copilot.agent.graph import new_run_id
    from copilot.db import apply_schema, connect

    settings = load_settings()
    run_id = new_run_id()
    with connect(settings.database_url) as conn:
        apply_schema(conn)
        conn.commit()
        async with Client(args.gateway_url) as client:
            tools = GatewayToolClient(client, run_id)
            if args.retriever == "stripe":
                retriever = StripeDocsRetriever(tools)
            else:
                from copilot.embed import LocalEmbedder
                from copilot.retrieval import VectorRetriever

                retriever = LocalDocsRetriever(VectorRetriever(conn, LocalEmbedder()))
            deps = Deps(
                model=build_model(args.model, provider=args.provider, aws_region=args.aws_region),
                retriever=retriever,
                tools=tools,
                operations=Operations(tools),
                stripe=HttpStripeReader(settings.stripe_secret_key),
                use_rewrite=not args.no_rewrite,
            )
            state = await build_graph(deps).ainvoke(
                {"scenario": args.scenario, "execute": args.execute, "run_id": run_id}
            )
        report = state["report"]
        conn.rollback()
        if report["calls"]:
            record_calls(conn, run_id, report["calls"])
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the agent on one scenario.")
    parser.add_argument("scenario")
    parser.add_argument("--execute", action="store_true", help="create the objects in the sandbox")
    parser.add_argument("--retriever", choices=("local", "stripe"), default="local")
    parser.add_argument("--model", choices=sorted(PRICES), default=DEV_MODEL)
    parser.add_argument("--provider", choices=("anthropic", "bedrock"), default="anthropic")
    parser.add_argument("--aws-region", default=os.environ.get("AWS_REGION"))
    parser.add_argument("--no-rewrite", action="store_true")
    parser.add_argument("--gateway-url", default=os.environ.get("GATEWAY_URL", GATEWAY_URL))
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args)), indent=2))


if __name__ == "__main__":
    main()
