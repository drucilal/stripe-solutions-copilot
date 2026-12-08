import pytest
from agent_fakes import DOCS, FakeModel, FakeRetriever, chunk

from copilot.agent.schemas import Rewrite
from copilot.evals.retrieval import Question
from copilot.evals.rewrite import evaluate, paired_difference_ci, to_markdown

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


def question(qid: str, text: str, page: str, type_: str) -> Question:
    return Question(qid, text, (f"{DOCS}{page}.md",), type_, "heldout2")


QUESTIONS = [
    question("q1", "plain one", "right-1", "paraphrased"),
    question("q2", "plain two", "right-2", "hard"),
]
RESULTS = {
    "plain one": [chunk(1, "wrong", "x"), chunk(2, "right-1", "x")],
    "plain two": [chunk(3, "wrong", "x")],
    "better one": [chunk(2, "right-1", "x")],
    "better two": [chunk(4, "right-2", "x")],
}


async def run(saved=None):
    model = FakeModel(rewrite=[Rewrite(queries=["better one"]), Rewrite(queries=["better two"])])
    outcome = await evaluate(
        QUESTIONS, FakeRetriever(RESULTS), model, {} if saved is None else saved
    )
    return outcome, model


async def test_before_and_after_are_scored_on_the_same_questions():
    outcome, _ = await run()
    overall = outcome["overall"]
    assert overall["before"]["hit_at_5"] == 0.5
    assert overall["after"]["hit_at_5"] == 1.0
    assert overall["before"]["mrr_at_10"] == 0.25
    assert overall["after"]["mrr_at_10"] == 1.0
    assert overall["difference"]["hit_at_5"] == 0.5
    assert set(outcome["by_type"]) == {"hard", "paraphrased"}
    assert outcome["by_type"]["hard"]["difference"]["mrr_at_10"] == 1.0


async def test_cost_and_latency_are_reported_per_query():
    outcome, _ = await run()
    per = outcome["rewrite_per_query"]
    assert per["cost_usd"] == pytest.approx(0.001)
    assert per["input_tokens"] == 100
    assert outcome["total_cost_usd"] == pytest.approx(0.002)
    # the rewritten side includes the model call's latency
    assert outcome["questions"][0]["after"]["latency_ms"] >= 5


async def test_saved_rewrites_are_reused_without_model_calls():
    saved = {}
    await run(saved)
    assert set(saved) == {"q1", "q2"}
    outcome, model = await run(saved)
    assert model.requests == []
    assert outcome["overall"]["after"]["hit_at_5"] == 1.0


async def test_markdown_lists_changed_questions():
    outcome, _ = await run()
    text = to_markdown(
        {"split": "heldout2", "date": "d", "commit": "c", "model": "m", "embedding_model": "e"}
        | outcome
    )
    assert "| paraphrased | 1 |" in text
    assert "**q2** (hard): reciprocal rank 0.00 -> 1.00" in text


def test_paired_interval_is_zero_width_when_nothing_changes():
    assert paired_difference_ci([1.0, 0.0, 1.0], [1.0, 0.0, 1.0]) == [0.0, 0.0]
    low, high = paired_difference_ci([0.0] * 10, [1.0] * 5 + [0.0] * 5)
    assert 0.0 < low < 0.5 < high <= 1.0
