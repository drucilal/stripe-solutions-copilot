"""The evaluation harness, driven by a retriever that returns scripted answers."""

import json

import pytest

from copilot.evals.retrieval import (
    Question,
    evaluate,
    latest_runs,
    load_questions,
    summary_markdown,
    to_markdown,
)
from copilot.retrieval import SearchResult

A, B, C, D = "a.md", "b.md", "c.md", "d.md"


class ScriptedRetriever:
    """Returns a fixed list of pages for each question."""

    def __init__(self, answers: dict[str, list[str]]):
        self.answers = answers
        self.calls: list[str] = []

    def search(self, query, k=5):
        self.calls.append(query)
        pages = self.answers.get(query, [])[:k]
        return [
            SearchResult(i, page, page.removesuffix(".md"), "Heading", "Docs text.", 1.0 / (i + 1))
            for i, page in enumerate(pages)
        ]


QUESTIONS = [
    Question("q1", "first", (A,), "direct", "dev"),
    Question("q2", "second", (B, D), "direct", "dev"),
    Question("q3", "third", (C,), "hard", "dev"),
    Question("q4", "fourth", (D,), "hard", "heldout"),
]
ANSWERS = {
    "first": [A, B],  # hit at 1
    "second": [A, A, B],  # second page, third chunk
    "third": [A, B, A, B, A, B, C],  # third page, outside the top 5 chunks
    "fourth": [A, B],  # missed
}


def test_evaluate_scores_each_question():
    outcome = evaluate(QUESTIONS, ScriptedRetriever(ANSWERS), warmup=0)
    rows = {row["id"]: row for row in outcome["questions"]}

    assert (rows["q1"]["hit_at_1"], rows["q1"]["hit_at_5"], rows["q1"]["reciprocal_rank"]) == (
        True,
        True,
        1.0,
    )
    assert (rows["q2"]["hit_at_1"], rows["q2"]["hit_at_5"], rows["q2"]["reciprocal_rank"]) == (
        False,
        True,
        0.5,
    )
    assert rows["q3"]["hit_at_5"] is False
    assert rows["q3"]["reciprocal_rank"] == pytest.approx(1 / 3)
    assert (rows["q4"]["hit_at_5"], rows["q4"]["reciprocal_rank"]) == (False, 0.0)


def test_evaluate_aggregates_overall_and_by_type():
    outcome = evaluate(QUESTIONS, ScriptedRetriever(ANSWERS), warmup=0)

    assert outcome["metrics"]["questions"] == 4
    assert outcome["metrics"]["hit_at_1"] == 0.25
    assert outcome["metrics"]["hit_at_5"] == 0.5
    assert outcome["metrics"]["mrr_at_10"] == pytest.approx((1 + 0.5 + 1 / 3 + 0) / 4)
    low, high = outcome["metrics"]["hit_at_5_ci"]
    assert low <= 0.5 <= high
    assert outcome["by_type"]["direct"]["hit_at_5"] == 1.0
    assert outcome["by_type"]["hard"]["hit_at_5"] == 0.0
    assert outcome["by_type"]["hard"]["questions"] == 2


def test_evaluate_times_every_repeat_but_not_the_warmup():
    ticks = iter(range(1000))
    retriever = ScriptedRetriever(ANSWERS)

    outcome = evaluate(QUESTIONS, retriever, repeats=3, warmup=2, clock=lambda: next(ticks) / 1000)

    assert len(retriever.calls) == 2 + 4 * 3
    assert outcome["latency_ms"]["samples"] == 12
    assert outcome["latency_ms"]["p50"] == pytest.approx(1.0)


def test_results_hold_urls_but_no_docs_text():
    outcome = evaluate(QUESTIONS, ScriptedRetriever(ANSWERS), warmup=0)
    saved = json.dumps(outcome)
    assert "Docs text." not in saved
    assert "Heading" not in saved
    assert outcome["questions"][0]["retrieved"] == ["a", "b"]


def make_run(method="vector", split="dev", tag="", **overrides):
    outcome = evaluate(QUESTIONS, ScriptedRetriever(ANSWERS), warmup=0)
    run = {
        "method": method,
        "split": split,
        "tag": tag,
        "date": "2026-12-07",
        "commit": "abc1234",
        "embedding_model": "fake",
        "reranker": None,
        "corpus": {"documents": 2, "chunks": 5},
        "settings": {"top_k": 10},
        **outcome,
    }
    return run | overrides


def test_markdown_report_has_metrics_and_lists_misses():
    text = to_markdown(make_run())

    assert "# Retrieval: vector on dev" in text
    assert "- Commit: abc1234" in text
    assert "| 4 | 0.25 | 0.50 (" in text
    assert "## Missed at 5 (2)" in text
    assert "**q3** (hard): third" in text
    assert "expected: `c`" in text
    assert "top 5: `a`, `b`, `a`, `b`, `a`" in text
    assert "**q1**" not in text


def test_load_questions_filters_by_split(tmp_path):
    path = tmp_path / "questions.jsonl"
    rows = [
        {
            "id": "q1",
            "question": "one",
            "expected_urls": [A],
            "type": "direct",
            "split": "dev",
            "notes": "",
        },
        {
            "id": "q2",
            "question": "two",
            "expected_urls": [B, C],
            "type": "hard",
            "split": "heldout",
            "notes": "n",
        },
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")

    assert [q.id for q in load_questions(path)] == ["q1", "q2"]
    assert [q.id for q in load_questions(path, "heldout")] == ["q2"]
    assert load_questions(path, "heldout")[0].expected_urls == (B, C)


def test_summary_uses_the_latest_untagged_run_per_method_and_split(tmp_path):
    old = make_run(date="2026-12-01", commit="old")
    new = make_run(date="2026-12-07", commit="new")
    tagged = make_run(date="2026-12-08", tag="rrf-k-10", commit="experiment")
    heldout = make_run(method="hybrid", split="heldout")
    for name, run in (
        ("2026-12-01-vector-dev", old),
        ("2026-12-07-vector-dev", new),
        ("2026-12-08-vector-dev-rrf-k-10", tagged),
        ("2026-12-07-hybrid-heldout", heldout),
    ):
        (tmp_path / f"{name}.json").write_text(json.dumps(run), encoding="utf-8")

    runs = latest_runs(tmp_path)
    text = summary_markdown(runs)

    assert runs[("vector", "dev")]["commit"] == "new"
    assert set(runs) == {("vector", "dev"), ("hybrid", "heldout")}
    assert "## dev (4 questions)" in text
    assert "| vector | 0.25 | 0.50 (" in text
    assert "| rerank | - | - | - | - |" in text
