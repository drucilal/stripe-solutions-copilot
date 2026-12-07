"""Embedder tests. The ones marked slow load the real model and are skipped without it."""

import math

import pytest
from fakes import FakeEmbedder

from copilot.embed import MODEL_NAME, QUERY_PREFIX, Embedder, document_text


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def length(v):
    return math.sqrt(sum(x * x for x in v))


def test_document_text_puts_the_heading_path_first():
    assert document_text("Payouts > Schedule", "Runs daily.") == "Payouts > Schedule\n\nRuns daily."


def test_document_text_without_a_heading_path():
    assert document_text("", "Runs daily.") == "Runs daily."


def test_fake_embedder_is_deterministic_and_unit_length():
    fake = FakeEmbedder()
    first = fake.embed_documents(["refund a payment", "create a customer"])
    assert first == fake.embed_documents(["refund a payment", "create a customer"])
    assert [len(v) for v in first] == [384, 384]
    assert length(first[0]) == pytest.approx(1.0)


def test_fake_embedder_puts_shared_words_closer():
    fake = FakeEmbedder()
    query = fake.embed_query("refund a card payment")
    near, far = fake.embed_documents(["how to refund a payment", "set up webhooks"])
    assert cosine(query, near) > cosine(query, far)


@pytest.fixture(scope="module")
def embedder():
    pytest.importorskip("sentence_transformers")
    from copilot.embed import LocalEmbedder

    return LocalEmbedder()


@pytest.mark.slow
def test_model_name_and_dimension_match_the_schema(embedder: Embedder):
    assert embedder.model_name == MODEL_NAME
    assert embedder.dimension == 384


@pytest.mark.slow
def test_vectors_have_the_right_size_and_unit_length(embedder):
    vectors = embedder.embed_documents(["Refund a payment.", "Create a customer."])
    assert [len(v) for v in vectors] == [384, 384]
    assert all(length(v) == pytest.approx(1.0, abs=1e-4) for v in vectors)
    assert length(embedder.embed_query("refunds")) == pytest.approx(1.0, abs=1e-4)


@pytest.mark.slow
def test_related_text_scores_higher_than_unrelated_text(embedder):
    query = embedder.embed_query("How do I give a customer their money back?")
    refund, webhook = embedder.embed_documents(
        [
            "Refunds\n\nTo refund a payment, create a Refund for the charge.",
            "Webhooks\n\nRegister an endpoint to receive event notifications.",
        ]
    )
    assert cosine(query, refund) > cosine(query, webhook) + 0.05


@pytest.mark.slow
def test_queries_get_the_instruction_prefix(embedder):
    text = "refund a payment"
    as_query = embedder.embed_query(text)
    as_document = embedder.embed_documents([text])[0]
    with_prefix = embedder.embed_documents([QUERY_PREFIX + text])[0]
    assert cosine(as_query, with_prefix) == pytest.approx(1.0, abs=1e-4)
    assert cosine(as_query, as_document) < 0.999


@pytest.mark.slow
def test_token_count_ignores_special_tokens(embedder):
    assert embedder.count_tokens("") == 0
    assert embedder.count_tokens("Refund a payment") == 4


@pytest.mark.slow
def test_token_count_is_not_capped_after_embedding(embedder):
    long_text = "word " * 2000
    embedder.embed_documents([long_text])
    assert embedder.count_tokens(long_text) == 2000


@pytest.mark.slow
def test_no_documents_gives_no_vectors(embedder):
    assert embedder.embed_documents([]) == []
