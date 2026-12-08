"""Score a retrieval method against the question set.

Run from agent/ with the database loaded:

    uv run python -m copilot.evals.retrieval --method vector|hybrid|rerank --split dev|heldout|heldout2|all
    uv run python -m copilot.evals.retrieval --summary
"""

import argparse
import json
import subprocess
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from copilot.evals.metrics import bootstrap_ci, hit_at_k, mean, percentile, reciprocal_rank
from copilot.ingest.download import REPO_ROOT
from copilot.retrieval import (
    CANDIDATES,
    EF_SEARCH,
    HEADING_UNWEIGHTED,
    HEADING_WEIGHTED,
    RRF_K,
    Retriever,
)

QUESTIONS_FILE = REPO_ROOT / "evals" / "retrieval" / "questions.jsonl"
RESULTS_DIR = REPO_ROOT / "evals" / "retrieval" / "results"
METHODS = ("vector", "hybrid", "rerank")
TOP_K = 10


@dataclass(frozen=True)
class Question:
    id: str
    question: str
    expected_urls: tuple[str, ...]
    type: str
    split: str
    notes: str = ""


def load_questions(path: Path, split: str = "all") -> list[Question]:
    questions = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            row["expected_urls"] = tuple(row["expected_urls"])
            questions.append(Question(**row))
    return [q for q in questions if split in ("all", q.split)]


def summarize(rows: list[dict]) -> dict:
    hit5 = [float(row["hit_at_5"]) for row in rows]
    rr = [row["reciprocal_rank"] for row in rows]
    return {
        "questions": len(rows),
        "hit_at_1": mean([float(row["hit_at_1"]) for row in rows]),
        "hit_at_5": mean(hit5),
        "hit_at_5_ci": list(bootstrap_ci(hit5)),
        "mrr_at_10": mean(rr),
        "mrr_at_10_ci": list(bootstrap_ci(rr)),
    }


def evaluate(
    questions: list[Question],
    retriever: Retriever,
    *,
    repeats: int = 1,
    warmup: int = 3,
    clock=time.perf_counter,
) -> dict:
    """Run every question and score it. Each search is timed `repeats` times.

    The first `warmup` questions are run once untimed so that one-off costs
    (first query on a model, cold database caches) stay out of the latency numbers.
    """
    for question in questions[:warmup]:
        retriever.search(question.question, TOP_K)

    rows = []
    latencies = []
    for question in questions:
        for _ in range(repeats):
            started = clock()
            results = retriever.search(question.question, TOP_K)
            latencies.append((clock() - started) * 1000.0)

        pages = [result.page_url for result in results]
        expected = set(question.expected_urls)
        rows.append(
            {
                "id": question.id,
                "type": question.type,
                "split": question.split,
                "question": question.question,
                "expected_urls": list(question.expected_urls),
                "hit_at_1": hit_at_k(pages, expected, 1),
                "hit_at_5": hit_at_k(pages, expected, 5),
                "reciprocal_rank": reciprocal_rank(pages, expected, TOP_K),
                # URLs only: no docs text goes into the results files
                "retrieved": [result.source_url for result in results],
                "retrieved_pages": pages,
            }
        )

    types = sorted({row["type"] for row in rows})
    return {
        "metrics": summarize(rows),
        "by_type": {t: summarize([row for row in rows if row["type"] == t]) for t in types},
        "latency_ms": {
            "p50": percentile(latencies, 50),
            "p95": percentile(latencies, 95),
            "samples": len(latencies),
        },
        "questions": rows,
    }


def short(url: str) -> str:
    return url.removeprefix("https://docs.stripe.com/").removesuffix(".md")


def interval(value: float, ci: list[float]) -> str:
    return f"{value:.2f} ({ci[0]:.2f}-{ci[1]:.2f})"


def to_markdown(run: dict) -> str:
    m = run["metrics"]
    latency = run["latency_ms"]
    overall = (
        f"| {m['questions']} | {m['hit_at_1']:.2f} | {interval(m['hit_at_5'], m['hit_at_5_ci'])} "
        f"| {interval(m['mrr_at_10'], m['mrr_at_10_ci'])} "
        f"| {latency['p50']:.0f} | {latency['p95']:.0f} |"
    )
    lines = [
        f"# Retrieval: {run['method']} on {run['split']}",
        "",
        f"- Date: {run['date']}",
        f"- Commit: {run['commit']}",
        f"- Embedding model: {run['embedding_model']}",
        f"- Reranker: {run['reranker'] or 'none'}",
        f"- Corpus: {run['corpus']['documents']} pages, {run['corpus']['chunks']} chunks",
        f"- Settings: {json.dumps(run['settings'], sort_keys=True)}",
        "",
        "| Questions | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 ms | p95 ms |",
        "|---|---|---|---|---|---|",
        overall,
        "",
        "| Type | Questions | hit@1 | hit@5 | MRR@10 |",
        "|---|---|---|---|---|",
    ]
    for name, t in run["by_type"].items():
        lines.append(
            f"| {name} | {t['questions']} | {t['hit_at_1']:.2f} | {t['hit_at_5']:.2f} "
            f"| {t['mrr_at_10']:.2f} |"
        )

    missed = [row for row in run["questions"] if not row["hit_at_5"]]
    lines += ["", f"## Missed at 5 ({len(missed)})", ""]
    for row in missed:
        got = ", ".join(f"`{short(page)}`" for page in row["retrieved_pages"][:5])
        want = ", ".join(f"`{short(url)}`" for url in row["expected_urls"])
        lines += [
            f"- **{row['id']}** ({row['type']}): {row['question']}",
            f"  - expected: {want}",
            f"  - top 5: {got}",
        ]
    if not missed:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def git_commit() -> str:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
        ).stdout.strip()

    commit = git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = git("status", "--porcelain", "--untracked-files=no")
    return f"{commit} (with uncommitted changes)" if dirty else commit


def build_retriever(method: str, conn, settings: dict) -> tuple[Retriever, str, str | None]:
    from copilot.embed import LocalEmbedder
    from copilot.retrieval import HybridRetriever, LocalReranker, RerankedRetriever, VectorRetriever

    embedder = LocalEmbedder()
    if method == "vector":
        return VectorRetriever(conn, embedder), embedder.model_name, None

    hybrid = HybridRetriever(
        conn,
        embedder,
        candidates=settings["candidates"],
        rrf_k=settings["rrf_k"],
        match_all=settings["keyword_match"] == "all",
        weights=HEADING_WEIGHTED if settings["heading_weight"] else HEADING_UNWEIGHTED,
        normalization=settings["ts_rank_normalization"],
    )
    if method == "hybrid":
        return hybrid, embedder.model_name, None

    reranker = LocalReranker()
    reranked = RerankedRetriever(hybrid, reranker, candidates=settings["candidates"])
    return reranked, embedder.model_name, reranker.model_name


def latest_runs(results_dir: Path) -> dict[tuple[str, str], dict]:
    """The newest untagged run for each (method, split)."""
    runs: dict[tuple[str, str], dict] = {}
    for path in sorted(results_dir.glob("*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        if not run.get("tag"):
            runs[(run["method"], run["split"])] = run
    return runs


def summary_markdown(runs: dict[tuple[str, str], dict]) -> str:
    def cell(run: dict | None) -> str:
        if run is None:
            return "- | - | - | -"
        m = run["metrics"]
        latency = run["latency_ms"]
        return (
            f"{m['hit_at_1']:.2f} | {interval(m['hit_at_5'], m['hit_at_5_ci'])} "
            f"| {interval(m['mrr_at_10'], m['mrr_at_10_ci'])} "
            f"| {latency['p50']:.0f} / {latency['p95']:.0f}"
        )

    lines = ["# Retrieval results", ""]
    for split in ("dev", "heldout"):
        count = next((r["metrics"]["questions"] for (_, s), r in runs.items() if s == split), 0)
        lines += [
            f"## {split} ({count} questions)",
            "",
            "| Method | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 / p95 ms |",
            "|---|---|---|---|---|",
        ]
        lines += [f"| {method} | {cell(runs.get((method, split)))} |" for method in METHODS]
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Score a retrieval method on the question set.")
    parser.add_argument("--method", choices=METHODS)
    parser.add_argument("--split", choices=("dev", "heldout", "heldout2", "all"), default="dev")
    parser.add_argument("--summary", action="store_true", help="write summary.md from saved runs")
    parser.add_argument("--repeats", type=int, default=3, help="timed runs per question")
    parser.add_argument("--candidates", type=int, default=CANDIDATES)
    parser.add_argument("--rrf-k", type=int, default=RRF_K)
    parser.add_argument("--keyword-match", choices=("any", "all"), default="any")
    parser.add_argument("--no-heading-weight", action="store_true")
    parser.add_argument("--ts-rank-normalization", type=int, default=0)
    parser.add_argument(
        "--tag", default="", help="label for an experiment; kept out of the summary"
    )
    parser.add_argument("--out-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()

    if args.summary:
        text = summary_markdown(latest_runs(args.out_dir))
        (args.out_dir / "summary.md").write_text(text, encoding="utf-8")
        print(text)
        return
    if args.method is None:
        parser.error("--method is required unless --summary is given")

    from copilot.db import connect
    from copilot.ingest.chunk import MAX_TOKENS, MIN_TOKENS

    settings = {"top_k": TOP_K, "chunk_max_tokens": MAX_TOKENS, "chunk_min_tokens": MIN_TOKENS}
    if args.method != "vector":
        settings |= {
            "candidates": args.candidates,
            "rrf_k": args.rrf_k,
            "keyword_match": args.keyword_match,
            "heading_weight": not args.no_heading_weight,
            "ts_rank_normalization": args.ts_rank_normalization,
        }
    settings["hnsw_ef_search"] = EF_SEARCH

    questions = load_questions(QUESTIONS_FILE, args.split)
    with connect() as conn:
        retriever, embedding_model, reranker = build_retriever(args.method, conn, settings)
        documents, chunks = conn.execute(
            "SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM chunks)"
        ).fetchone()
        conn.commit()
        outcome = evaluate(questions, retriever, repeats=args.repeats)

    run = {
        "method": args.method,
        "split": args.split,
        "tag": args.tag,
        "date": date.today().isoformat(),
        "commit": git_commit(),
        "embedding_model": embedding_model,
        "reranker": reranker,
        "corpus": {"documents": documents, "chunks": chunks},
        "settings": settings,
        **outcome,
    }
    name = "-".join(part for part in (run["date"], args.method, args.split, args.tag) if part)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / f"{name}.json").write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    markdown = to_markdown(run)
    (args.out_dir / f"{name}.md").write_text(markdown, encoding="utf-8")
    print(markdown)


if __name__ == "__main__":
    main()
