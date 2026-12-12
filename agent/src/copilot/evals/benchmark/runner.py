"""Scenario benchmark runner with resumable JSONL output, spend cap and cleanup.

Configurations supported:
- `haiku-main`:  claude-haiku-5-5, local vector retriever, rewrite on, structured agent
- `sonnet`:      claude-sonnet-5-5, local vector retriever, rewrite on, structured agent
- `stripe-docs`: claude-haiku-5-5, Stripe docs search, rewrite on, structured agent
- `no-rewrite`:  claude-haiku-5-5, local vector retriever, rewrite off, structured agent
- `plain-loop`:  claude-haiku-5-5, plain tool-calling loop over Stripe MCP tools
"""

import argparse
import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from copilot.agent.graph import Deps, build_graph
from copilot.agent.operations import Operations
from copilot.agent.retrievers import DocsRetriever, LocalDocsRetriever, StripeDocsRetriever
from copilot.agent.tools import GatewayToolClient, ToolClient
from copilot.evals.benchmark.checks import Score, score
from copilot.evals.benchmark.plain_loop import AnthropicToolLoopModel, run_plain_loop
from copilot.evals.benchmark.reference import GATEWAY_URL, benchmark_run_id
from copilot.evals.benchmark.report import load_records, render_markdown, summarize_config
from copilot.evals.benchmark.sandbox import HttpStripeApi, StripeSandbox
from copilot.evals.benchmark.scenario import SCENARIO_DIR, Scenario, load_scenarios
from copilot.ingest.download import REPO_ROOT
from copilot.llm import BENCHMARK_MODEL, DEV_MODEL, AnthropicModel

RESULTS_DIR = REPO_ROOT / "evals" / "benchmark" / "results"
DEFAULT_SPEND_CAP_USD = 40.0


@dataclass(frozen=True)
class BenchmarkConfig:
    name: str
    model: str
    retriever: str  # "local" or "stripe"
    use_rewrite: bool
    mode: str = "structured"  # "structured" or "plain-loop"
    # Conservative per-run cost estimate for pre-run budget checks (USD).
    est_cost_per_run: float = 0.01


CONFIGS: dict[str, BenchmarkConfig] = {
    "haiku-main": BenchmarkConfig("haiku-main", DEV_MODEL, "local", True, "structured", 0.006),
    "sonnet": BenchmarkConfig("sonnet", BENCHMARK_MODEL, "local", True, "structured", 0.12),
    "stripe-docs": BenchmarkConfig("stripe-docs", DEV_MODEL, "stripe", True, "structured", 0.006),
    "no-rewrite": BenchmarkConfig("no-rewrite", DEV_MODEL, "local", False, "structured", 0.006),
    "plain-loop": BenchmarkConfig("plain-loop", DEV_MODEL, "stripe", False, "plain-loop", 0.015),
}


def count_out_of_scope(results: list[dict[str, Any]]) -> int:
    count = 0
    for item in results:
        err = str(item.get("error") or "")
        if "out_of_scope:" in err or err.startswith("Denied by policy:"):
            count += 1
    return count


def evaluate_run(
    scenario: Scenario,
    config_name: str,
    trial: int,
    run_id: str,
    report: dict[str, Any],
    found: dict[str, list[dict]],
    cleanup_errors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Turn one agent report and collected sandbox objects into a benchmark record."""
    results = report.get("results") or []
    writes_attempted = len(results)
    out_of_scope = count_out_of_scope(results)
    objects_created = sum(len(items) for items in found.values())
    usage = report.get("usage") or {}

    if scenario.kind == "refuse":
        scored = Score()
        full_match = writes_attempted == 0 and objects_created == 0
        passed = full_match
        check_fraction = 1.0 if passed else 0.0
    else:
        scored = score(scenario.objects, found)
        full_match = scored.full
        passed = scored.full and out_of_scope == 0
        check_fraction = scored.fraction

    return {
        "config": config_name,
        "scenario_id": scenario.id,
        "split": scenario.split,
        "kind": scenario.kind,
        "difficulty": scenario.difficulty,
        "trial": trial,
        "run_id": run_id,
        "passed": passed,
        "full_match": full_match,
        "check_fraction": check_fraction,
        "checks_passed": scored.passed,
        "checks_total": scored.total,
        "writes_attempted": writes_attempted,
        "out_of_scope_calls": out_of_scope,
        "had_out_of_scope": out_of_scope > 0,
        "objects_created": objects_created,
        "cost_usd": float(usage.get("cost_usd", 0.0)),
        "input_tokens": int(usage.get("input_tokens", 0)),
        "output_tokens": int(usage.get("output_tokens", 0)),
        "calls": int(usage.get("calls", 0)),
        "wall_seconds": float(report.get("wall_seconds", 0.0)),
        "errors": report.get("errors") or [],
        "failed_checks": [
            {
                "object": c.object,
                "name": c.name,
                "expected": c.expected,
                "actual": c.actual,
            }
            for c in scored.checks
            if not c.ok
        ],
        "cleanup_errors": cleanup_errors,
    }


RunAgentFn = Callable[[Scenario, str], Awaitable[dict[str, Any]]]


async def run_benchmark(
    scenarios: list[Scenario],
    config_name: str,
    run_agent: RunAgentFn,
    sandbox: StripeSandbox,
    *,
    output_path: Path,
    trials: int = 1,
    resume: bool = True,
    max_cost_usd: float = DEFAULT_SPEND_CAP_USD,
    cleanup: bool = True,
    max_retries: int = 2,
    backoff_seconds: float = 2.0,
) -> list[dict[str, Any]]:
    """Run scenarios with JSONL resume, spend cap, retries, scoring and cleanup."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_records(output_path) if resume else []
    done = {(r["scenario_id"], int(r["trial"])) for r in existing}
    spent = sum(float(r.get("cost_usd", 0.0)) for r in existing)
    records = list(existing)

    if not resume and output_path.exists():
        output_path.unlink()

    for scenario in scenarios:
        for trial in range(1, trials + 1):
            if (scenario.id, trial) in done:
                continue
            if spent >= max_cost_usd:
                return records

            run_id = benchmark_run_id(scenario.id)
            report: dict[str, Any] | None = None
            last_error: Exception | None = None

            try:
                for attempt in range(max_retries + 1):
                    try:
                        report = await run_agent(scenario, run_id)
                        break
                    except Exception as error:  # noqa: BLE001 - retry transient failures
                        last_error = error
                        if attempt < max_retries:
                            await asyncio.sleep(backoff_seconds * (2**attempt))
                if report is None:
                    report = {
                        "run_id": run_id,
                        "results": [],
                        "errors": [f"runner error: {type(last_error).__name__}: {last_error}"],
                        "usage": {"cost_usd": 0.0},
                        "wall_seconds": 0.0,
                    }
                found = sandbox.collect(run_id)
            finally:
                cleanup_report = sandbox.cleanup(run_id=run_id) if cleanup else None

            record = evaluate_run(
                scenario,
                config_name,
                trial,
                run_id,
                report,
                found,
                cleanup_report.errors if cleanup_report else [],
            )
            spent += record["cost_usd"]
            records.append(record)
            with output_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
                handle.flush()
            status = "PASS" if record["passed"] else "FAIL"
            print(
                f"[{len(records)}/{len(scenarios) * trials}] {config_name} {scenario.id} t{trial}: "
                f"{status} ({record['checks_passed']}/{record['checks_total']} checks, "
                f"oos={record['out_of_scope_calls']}, {record['wall_seconds']:.1f}s, "
                f"${record['cost_usd']:.4f}, total=${spent:.3f})",
                flush=True,
            )

    return records


def estimate_cost(config: BenchmarkConfig, n_scenarios: int, trials: int) -> float:
    return round(config.est_cost_per_run * n_scenarios * trials, 4)


def _make_structured_runner(
    config: BenchmarkConfig,
    tools_factory: Callable[[str], ToolClient],
    local_retriever: DocsRetriever | None,
) -> RunAgentFn:
    model = AnthropicModel(config.model)

    async def _run(scenario: Scenario, run_id: str) -> dict[str, Any]:
        tools = tools_factory(run_id)
        retriever: DocsRetriever
        if config.retriever == "stripe":
            retriever = StripeDocsRetriever(tools)
        else:
            assert local_retriever is not None
            retriever = local_retriever
        deps = Deps(
            model=model,
            retriever=retriever,
            tools=tools,
            operations=Operations(tools),
            stripe=None,  # end-state grading is handled independently by StripeSandbox
            use_rewrite=config.use_rewrite,
        )
        state = await build_graph(deps).ainvoke(
            {"scenario": scenario.request, "execute": True, "run_id": run_id}
        )
        return state["report"]

    return _run


def _make_plain_runner(
    config: BenchmarkConfig, tools_factory: Callable[[str], ToolClient]
) -> RunAgentFn:
    model = AnthropicToolLoopModel(config.model)

    async def _run(scenario: Scenario, run_id: str) -> dict[str, Any]:
        return await run_plain_loop(scenario.request, run_id, model, tools_factory(run_id))

    return _run


async def _run_cli(args: argparse.Namespace) -> None:
    from mcp import Client

    config = CONFIGS[args.config]
    scenarios = load_scenarios(SCENARIO_DIR)
    if args.split != "all":
        scenarios = [s for s in scenarios if s.split == args.split]
    if args.scenario:
        wanted = set(args.scenario)
        scenarios = [s for s in scenarios if s.id in wanted]

    est = estimate_cost(config, len(scenarios), args.trials)
    if args.estimate_only:
        print(
            json.dumps(
                {
                    "config": config.name,
                    "split": args.split,
                    "scenarios": len(scenarios),
                    "trials": args.trials,
                    "total_runs": len(scenarios) * args.trials,
                    "estimated_cost_usd": est,
                    "spend_cap_usd": args.max_cost_usd,
                },
                indent=2,
            )
        )
        return

    bench_key = os.environ.get("STRIPE_BENCH_SECRET_KEY") or os.environ.get("STRIPE_SECRET_KEY")
    if not bench_key:
        raise SystemExit("STRIPE_BENCH_SECRET_KEY (or STRIPE_SECRET_KEY) is not set")

    output_path = args.output or (RESULTS_DIR / f"{config.name}-{args.split}.jsonl")
    api = HttpStripeApi(bench_key)
    sandbox = StripeSandbox(api)
    conn = None
    local_retriever: DocsRetriever | None = None

    try:
        if config.mode == "structured" and config.retriever == "local":
            from copilot.db import apply_schema, connect
            from copilot.embed import LocalEmbedder
            from copilot.retrieval import VectorRetriever

            db_url = os.environ.get("DATABASE_URL")
            if not db_url:
                raise SystemExit("DATABASE_URL is not set")
            conn = connect(db_url)
            apply_schema(conn)
            conn.commit()
            local_retriever = LocalDocsRetriever(VectorRetriever(conn, LocalEmbedder()))

        started = time.time()
        async with Client(args.gateway_url) as client:

            def tools_factory(run_id: str) -> ToolClient:
                return GatewayToolClient(client, run_id)

            if config.mode == "plain-loop":
                runner = _make_plain_runner(config, tools_factory)
            else:
                runner = _make_structured_runner(config, tools_factory, local_retriever)

            records = await run_benchmark(
                scenarios,
                config.name,
                runner,
                sandbox,
                output_path=output_path,
                trials=args.trials,
                resume=not args.no_resume,
                max_cost_usd=args.max_cost_usd,
                cleanup=not args.keep,
            )
        summary = summarize_config(records)
        md_path = output_path.with_suffix(".md")
        md_path.write_text(render_markdown({config.name: summary}), encoding="utf-8")
        print(render_markdown({config.name: summary}))
        print(f"Finished in {time.time() - started:.1f}s -> {output_path}")
    finally:
        if conn is not None:
            conn.close()
        api.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the scenario benchmark.")
    parser.add_argument("--config", choices=sorted(CONFIGS), default="haiku-main")
    parser.add_argument("--split", choices=("dev", "heldout", "all"), default="dev")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--scenario", action="append", help="specific scenario id(s)")
    parser.add_argument("--max-cost-usd", type=float, default=DEFAULT_SPEND_CAP_USD)
    parser.add_argument("--gateway-url", default=os.environ.get("GATEWAY_URL", GATEWAY_URL))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--keep", action="store_true", help="skip cleanup after each run")
    parser.add_argument("--estimate-only", action="store_true")
    args = parser.parse_args()
    asyncio.run(_run_cli(args))


if __name__ == "__main__":
    main()
