from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from copilot.llm import (
    BEDROCK_MODEL_IDS,
    PRICES,
    SHARED_PREFIX,
    AnthropicModel,
    BedrockModel,
    ModelError,
    build_model,
    cost_usd,
    record_calls,
    totals,
)


class Answer(BaseModel):
    text: str


class FakeMessages:
    def __init__(self, response) -> None:
        self.response = response
        self.requests: list[dict] = []

    async def parse(self, **request):
        self.requests.append(request)
        return self.response


HI = Answer(text="hi")


def response(stop_reason="end_turn", parsed=HI, **usage):
    counts = {
        "input_tokens": 120,
        "output_tokens": 30,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 900,
    } | usage
    return SimpleNamespace(
        stop_reason=stop_reason, parsed_output=parsed, usage=SimpleNamespace(**counts)
    )


def model_with(reply) -> tuple[AnthropicModel, FakeMessages]:
    messages = FakeMessages(reply)
    return AnthropicModel(client=SimpleNamespace(messages=messages)), messages


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_cost_uses_each_token_rate():
    # 1M of each on Haiku: 0.10 input + 0.125 cache write + 0.01 cache read + 0.50 output
    assert cost_usd("claude-haiku-5-5", 10**6, 10**6, 10**6, 10**6) == pytest.approx(0.735)
    assert cost_usd("claude-sonnet-5-5", 10**6, 0, 0, 10**6) == pytest.approx(12.0)
    assert cost_usd("claude-sonnet-5-5", 0, 10**6, 10**6, 0) == pytest.approx(2.6)


def test_cache_write_costs_a_quarter_more_than_input():
    for price in PRICES.values():
        assert price.cache_write == pytest.approx(price.input * 1.25)
        assert price.cache_read < price.input


def test_a_model_without_a_recorded_price_is_refused():
    with pytest.raises(ValueError, match="no price"):
        AnthropicModel("claude-unknown", client=object())
    with pytest.raises(ValueError, match="no price"):
        BedrockModel("claude-unknown", client=object())
    with pytest.raises(ValueError, match="unknown model provider"):
        build_model(provider="unknown")


@pytest.mark.anyio
async def test_bedrock_model_sends_bedrock_id_and_logs_logical_model_cost():
    messages = FakeMessages(response())
    model = BedrockModel(
        "claude-haiku-5-5",
        aws_region="us-east-1",
        client=SimpleNamespace(messages=messages),
    )
    answer, call = await model.parse(
        node="design", instructions="Design.", content="scenario", schema=Answer
    )
    assert answer == Answer(text="hi")
    assert model.aws_region == "us-east-1"
    [request] = messages.requests
    assert request["model"] == BEDROCK_MODEL_IDS["claude-haiku-5-5"]
    assert call.model == "claude-haiku-5-5"
    assert call.cost_usd == pytest.approx((120 * 0.10 + 900 * 0.01 + 30 * 0.50) / 1e6)


@pytest.mark.anyio
async def test_parse_sends_the_cached_prefix_and_returns_usage_and_cost():
    model, messages = model_with(response())
    answer, call = await model.parse(
        node="rewrite", instructions="Do the task.", content="the scenario", schema=Answer
    )
    assert answer == Answer(text="hi")
    [request] = messages.requests
    assert request["model"] == "claude-haiku-5-5"
    assert request["system"] == [
        {"type": "text", "text": SHARED_PREFIX, "cache_control": {"type": "ephemeral"}}
    ]
    assert request["messages"] == [{"role": "user", "content": "Do the task.\n\nthe scenario"}]
    assert request["output_format"] is Answer
    assert (call.node, call.input_tokens, call.cache_read_tokens, call.output_tokens) == (
        "rewrite",
        120,
        900,
        30,
    )
    assert call.cost_usd == pytest.approx((120 * 0.10 + 900 * 0.01 + 30 * 0.50) / 1e6)


@pytest.mark.anyio
async def test_the_prefix_is_identical_for_every_node_so_one_cache_entry_serves_all():
    model, messages = model_with(response())
    await model.parse(node="rewrite", instructions="a", content="x", schema=Answer)
    await model.parse(node="design", instructions="b", content="y", schema=Answer)
    assert messages.requests[0]["system"] == messages.requests[1]["system"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "reply",
    [response(stop_reason="refusal"), response(stop_reason="max_tokens"), response(parsed=None)],
)
async def test_a_refusal_or_cut_off_answer_raises(reply):
    model, _ = model_with(reply)
    with pytest.raises(ModelError):
        await model.parse(node="design", instructions="a", content="x", schema=Answer)


def test_totals():
    calls = [
        {"input_tokens": 1, "cache_write_tokens": 2, "cache_read_tokens": 3, "output_tokens": 4,
         "cost_usd": 0.5, "latency_ms": 10},
        {"input_tokens": 10, "cache_write_tokens": 0, "cache_read_tokens": 30, "output_tokens": 40,
         "cost_usd": 0.25, "latency_ms": 5},
    ]  # fmt: skip
    assert totals(calls) == {
        "input_tokens": 11,
        "cache_write_tokens": 2,
        "cache_read_tokens": 33,
        "output_tokens": 44,
        "cost_usd": 0.75,
        "model_latency_ms": 15,
        "calls": 2,
    }


def test_model_calls_are_stored_per_run(conn):
    call = {"node": "design", "model": "claude-haiku-5-5", "input_tokens": 120,
            "cache_write_tokens": 0, "cache_read_tokens": 900, "output_tokens": 30,
            "cost_usd": 0.000036, "latency_ms": 800}  # fmt: skip
    record_calls(conn, "run_1", [call, call | {"node": "plan"}])
    rows = conn.execute(
        "SELECT node, input_tokens, cache_read_tokens, cost_usd FROM model_calls "
        "WHERE run_id = 'run_1' ORDER BY id"
    ).fetchall()
    assert rows == [("design", 120, 900, 0.000036), ("plan", 120, 900, 0.000036)]
    conn.execute("DELETE FROM model_calls")
    conn.commit()
