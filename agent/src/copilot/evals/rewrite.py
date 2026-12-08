"""Does rewriting a question into Stripe's terms help vector search?

Scores the same questions twice, with the question as written and with the
agent's rewrite step in front, and reports both plus the paired difference.

    uv run --env-file ../.env python -m copilot.evals.rewrite --split heldout2

Rewrites are saved next to the results, so a second run makes no model calls.
"""

import argparse
import asyncio
import json
import random
import time
from datetime import date
from pathlib import Path

from copilot.agent.graph import rewrite_question
from copilot.agent.retrievers import DocsRetriever, LocalDocsRetriever, search_all
from copilot.evals.metrics import hit_at_k, mean, percentile, reciprocal_rank
from copilot.evals.retrieval import (
    QUESTIONS_FILE,
    RESULTS_DIR,
    TOP_K,
    Question,
    git_commit,
    interval,
    load_questions,
    summarize,
)
from copilot.llm import DEV_MODEL, ModelClient, as_dict, totals


def paired_difference_ci(
    before: list[float], after: list[float], *, samples: int = 10_000, seed: int = 0
) -> list[float]:
    """95% bootstrap interval for mean(after - before), resampling questions."""
    differences = [a - b for a, b in zip(after, before, strict=True)]
    rng = random.Random(seed)
    n = len(differences)
    means = sorted(mean(rng.choices(differences, k=n)) for _ in range(samples))
    return [means[int(0.025 * samples)], means[int(0.975 * samples) - 1]]


def score(question: Question, results: list) -> dict:
    pages = [result.page_url for result in results]
    expected = set(question.expected_urls)
    return {
        "hit_at_1": hit_at_k(pages, expected, 1),
        "hit_at_5": hit_at_k(pages, expected, 5),
        "reciprocal_rank": reciprocal_rank(pages, expected, TOP_K),
        "retrieved_pages": pages,
    }


def compare(rows: list[dict]) -> dict:
    before = [row["before"] for row in rows]
    after = [row["after"] for row in rows]
    difference = {}
    for name, key in (("hit_at_5", "hit_at_5"), ("mrr_at_10", "reciprocal_rank")):
        b = [float(row[key]) for row in before]
        a = [float(row[key]) for row in after]
        difference[name] = mean(a) - mean(b)
        difference[f"{name}_ci"] = paired_difference_ci(b, a)
    return {"before": summarize(before), "after": summarize(after), "difference": difference}


async def evaluate(
    questions: list[Question],
    retriever: DocsRetriever,
    model: ModelClient,
    saved: dict[str, dict],
    clock=time.perf_counter,
) -> dict:
    await retriever.search(questions[0].question, TOP_K)  # warm up, untimed
    rows = []
    for question in questions:
        started = clock()
        plain = await retriever.search(question.question, TOP_K)
        plain_ms = (clock() - started) * 1000.0

        if question.id not in saved:
            queries, call = await rewrite_question(model, question.question)
            saved[question.id] = {"queries": queries, "call": as_dict(call)}
        rewrite = saved[question.id]
        started = clock()
        rewritten = await search_all(retriever, rewrite["queries"], TOP_K)
        search_ms = (clock() - started) * 1000.0
        rows.append(
            {
                "id": question.id,
                "type": question.type,
                "question": question.question,
                "queries": rewrite["queries"],
                "expected_urls": list(question.expected_urls),
                "before": score(question, plain) | {"latency_ms": plain_ms},
                "after": score(question, rewritten)
                | {"latency_ms": search_ms + rewrite["call"]["latency_ms"]},
                "call": rewrite["call"],
            }
        )
    calls = [row["call"] for row in rows]
    usage = totals(calls)
    n = len(rows)
    return {
        "overall": compare(rows),
        "by_type": {
            t: compare([row for row in rows if row["type"] == t])
            for t in sorted({row["type"] for row in rows})
        },
        "latency_ms": {
            side: {
                "p50": percentile([row[side]["latency_ms"] for row in rows], 50),
                "p95": percentile([row[side]["latency_ms"] for row in rows], 95),
            }
            for side in ("before", "after")
        },
        "rewrite_per_query": {
            "cost_usd": usage["cost_usd"] / n,
            "input_tokens": usage["input_tokens"] / n,
            "cache_write_tokens": usage["cache_write_tokens"] / n,
            "cache_read_tokens": usage["cache_read_tokens"] / n,
            "output_tokens": usage["output_tokens"] / n,
            "model_latency_ms_p50": percentile([c["latency_ms"] for c in calls], 50),
            "model_latency_ms_p95": percentile([c["latency_ms"] for c in calls], 95),
        },
        "total_cost_usd": usage["cost_usd"],
        "questions": rows,
    }


def to_markdown(run: dict) -> str:
    def row(label: str, c: dict) -> str:
        b, a, d = c["before"], c["after"], c["difference"]
        return (
            f"| {label} | {b['questions']} | {interval(b['hit_at_5'], b['hit_at_5_ci'])} "
            f"| {interval(a['hit_at_5'], a['hit_at_5_ci'])} "
            f"| {d['hit_at_5']:+.2f} ({d['hit_at_5_ci'][0]:+.2f} to {d['hit_at_5_ci'][1]:+.2f}) "
            f"| {interval(b['mrr_at_10'], b['mrr_at_10_ci'])} "
            f"| {interval(a['mrr_at_10'], a['mrr_at_10_ci'])} "
            f"| {d['mrr_at_10']:+.2f} ({d['mrr_at_10_ci'][0]:+.2f} to {d['mrr_at_10_ci'][1]:+.2f}) |"
        )

    per, latency = run["rewrite_per_query"], run["latency_ms"]
    lines = [
        f"# Query rewriting on {run['split']}: vector search before and after",
        "",
        f"- Date: {run['date']}",
        f"- Commit: {run['commit']}",
        f"- Rewrite model: {run['model']}",
        f"- Embedding model: {run['embedding_model']}",
        "",
        "Intervals are 95% bootstrap intervals over questions; the change column is paired.",
        "",
        "| Questions | n | hit@5 before | hit@5 after | change | MRR@10 before | MRR@10 after | change |",
        "|---|---|---|---|---|---|---|---|",
        row("all", run["overall"]),
        *[row(name, c) for name, c in run["by_type"].items()],
        "",
        "| Per query | before | after |",
        "|---|---|---|",
        f"| latency p50 ms | {latency['before']['p50']:.0f} | {latency['after']['p50']:.0f} |",
        f"| latency p95 ms | {latency['before']['p95']:.0f} | {latency['after']['p95']:.0f} |",
        f"| model cost USD | 0 | {per['cost_usd']:.6f} |",
        "",
        (
            f"Rewrite call per query: {per['input_tokens']:.0f} input, "
            f"{per['cache_write_tokens']:.0f} cache write, {per['cache_read_tokens']:.0f} cache read, "
            f"{per['output_tokens']:.0f} output tokens; model latency p50 "
            f"{per['model_latency_ms_p50']:.0f} ms, p95 {per['model_latency_ms_p95']:.0f} ms. "
            f"Total for the run: ${run['total_cost_usd']:.4f}."
        ),
        "",
        "## Questions whose result changed",
        "",
    ]
    for q in run["questions"]:
        if q["before"]["reciprocal_rank"] != q["after"]["reciprocal_rank"]:
            lines.append(
                f"- **{q['id']}** ({q['type']}): reciprocal rank "
                f"{q['before']['reciprocal_rank']:.2f} -> {q['after']['reciprocal_rank']:.2f}; "
                f"queries: {json.dumps(q['queries'])}"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Vector search with and without query rewriting.")
    parser.add_argument("--split", default="heldout2")
    parser.add_argument("--model", default=DEV_MODEL)
    parser.add_argument("--out-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()

    from copilot.db import connect
    from copilot.embed import LocalEmbedder
    from copilot.llm import AnthropicModel
    from copilot.retrieval import VectorRetriever

    saved_path = args.out_dir / f"rewrite-{args.split}-queries.json"
    saved = json.loads(saved_path.read_text(encoding="utf-8")) if saved_path.exists() else {}
    questions = load_questions(QUESTIONS_FILE, args.split)
    embedder = LocalEmbedder()
    with connect() as conn:
        retriever = LocalDocsRetriever(VectorRetriever(conn, embedder))
        try:
            outcome = asyncio.run(evaluate(questions, retriever, AnthropicModel(args.model), saved))
        finally:
            # keep finished rewrites even if the run is interrupted
            args.out_dir.mkdir(parents=True, exist_ok=True)
            saved_path.write_text(json.dumps(saved, indent=1), encoding="utf-8")
    run = {
        "split": args.split,
        "date": date.today().isoformat(),
        "commit": git_commit(),
        "model": args.model,
        "embedding_model": embedder.model_name,
        **outcome,
    }
    stem = f"rewrite-{args.split}"
    (args.out_dir / f"{stem}.json").write_text(json.dumps(run, indent=1), encoding="utf-8")
    text = to_markdown(run)
    (args.out_dir / f"{stem}.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
