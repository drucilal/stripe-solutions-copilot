"""Retriever tests: rank fusion on hand-made rankings, the rest against the test database."""

import pytest
from fakes import FakeEmbedder, FakeReranker
from pgvector import Vector

from copilot.retrieval import (
    HEADING_UNWEIGHTED,
    HybridRetriever,
    RerankedRetriever,
    VectorRetriever,
    keyword_search,
    reciprocal_rank_fusion,
)


def test_rrf_scores_are_one_over_k_plus_rank():
    fused = reciprocal_rank_fusion([[10, 20, 30]], k=60)
    assert fused == [(10, 1 / 61), (20, 1 / 62), (30, 1 / 63)]


def test_rrf_adds_scores_for_items_in_both_lists():
    fused = dict(reciprocal_rank_fusion([[1, 2, 3], [3, 1, 4]], k=60))
    assert fused[1] == pytest.approx(1 / 61 + 1 / 62)
    assert fused[3] == pytest.approx(1 / 63 + 1 / 61)
    assert fused[2] == pytest.approx(1 / 62)
    assert fused[4] == pytest.approx(1 / 63)


def test_rrf_item_in_both_lists_beats_item_at_the_top_of_one():
    order = [item for item, _ in reciprocal_rank_fusion([[1, 2, 3], [4, 2, 5]], k=60)]
    assert order[0] == 2


def test_rrf_small_k_favours_top_ranks():
    # 9 is first in one list; 5 is third in both
    rankings = [[9, 1, 5], [2, 3, 5]]
    assert reciprocal_rank_fusion(rankings, k=60)[0][0] == 5
    assert reciprocal_rank_fusion(rankings, k=0)[0][0] == 9


def test_rrf_ties_keep_first_seen_order():
    order = [item for item, _ in reciprocal_rank_fusion([[7, 8], [9, 6]], k=60)]
    assert order == [7, 9, 8, 6]


def test_rrf_with_an_empty_list():
    assert reciprocal_rank_fusion([[1, 2], []], k=60) == [(1, 1 / 61), (2, 1 / 62)]
    assert reciprocal_rank_fusion([[], []]) == []


def axis(i: int) -> list[float]:
    values = [0.0] * 384
    values[i] = 1.0
    return values


def near(i: int, j: int) -> list[float]:
    """Mostly along axis i, leaning a little towards axis j."""
    values = [0.0] * 384
    values[i], values[j] = 0.9, 0.1
    return values


class StubEmbedder(FakeEmbedder):
    """Returns a fixed query vector, so a test decides what the vector search finds."""

    def __init__(self, query_vector):
        self.query_vector = query_vector

    def embed_query(self, text):
        return self.query_vector


CHUNKS = [
    # (heading path, content, embedding)
    ("Refunds", "Return money to a customer.", axis(0)),
    ("Refunds > Partial", "Refund part of a charge.", near(0, 1)),
    ("Webhooks", "Receive event notifications.", axis(2)),
    ("Disputes", "Respond with evidence about a refund.", axis(3)),
]


@pytest.fixture
def db(conn):
    (document_id,) = conn.execute(
        """
        INSERT INTO documents (url, path, title, section, sha256, fetched_at)
        VALUES ('https://docs.stripe.com/guide.md', 'pages/guide.md', 'Guide', 'Docs', 'abc', now())
        RETURNING id
        """
    ).fetchone()
    for index, (heading_path, content, embedding) in enumerate(CHUNKS):
        conn.execute(
            """
            INSERT INTO chunks (document_id, chunk_index, heading_path, content, token_count,
                                source_url, embedding, embedding_model)
            VALUES (%s, %s, %s, %s, 5, %s, %s, 'fake')
            """,
            (
                document_id,
                index,
                heading_path,
                content,
                f"https://docs.stripe.com/guide#{index}",
                Vector(embedding),
            ),
        )
    conn.commit()
    return conn


def headings(results):
    return [r.heading_path for r in results]


def test_vector_retriever_ranks_by_cosine_similarity(db):
    results = VectorRetriever(db, StubEmbedder(axis(0))).search("anything", k=3)

    assert headings(results)[:2] == ["Refunds", "Refunds > Partial"]
    assert results[0].score == pytest.approx(1.0)
    assert results[1].score == pytest.approx(0.9 / (0.9**2 + 0.1**2) ** 0.5)
    assert [r.score for r in results] == sorted((r.score for r in results), reverse=True)


def test_results_carry_every_field(db):
    (top,) = VectorRetriever(db, StubEmbedder(axis(2))).search("anything", k=1)

    assert isinstance(top.chunk_id, int)
    assert top.page_url == "https://docs.stripe.com/guide.md"
    assert top.source_url == "https://docs.stripe.com/guide#2"
    assert top.heading_path == "Webhooks"
    assert top.content == "Receive event notifications."


def test_k_limits_the_number_of_results(db):
    retriever = VectorRetriever(db, StubEmbedder(axis(0)))
    assert len(retriever.search("anything", k=2)) == 2
    assert len(retriever.search("anything", k=10)) == len(CHUNKS)


def test_keyword_search_matches_any_word_by_default(db):
    assert headings(keyword_search(db, "how do webhooks work", 10)) == ["Webhooks"]
    assert keyword_search(db, "how do webhooks work", 10, match_all=True) == []


def test_keyword_search_weights_heading_matches(db):
    # "refund" is in the heading path of two chunks and only in the body of Disputes
    weighted = headings(keyword_search(db, "refund", 10))
    assert weighted[-1] == "Disputes"
    scores = {r.heading_path: r.score for r in keyword_search(db, "refund", 10)}
    flat = {
        r.heading_path: r.score
        for r in keyword_search(db, "refund", 10, weights=HEADING_UNWEIGHTED)
    }
    assert scores["Refunds"] > scores["Disputes"]
    assert flat["Refunds"] == pytest.approx(flat["Disputes"])


def test_keyword_search_with_only_stop_words_finds_nothing(db):
    assert keyword_search(db, "how do I the", 10) == []


def test_hybrid_puts_a_chunk_found_by_both_searches_first(db):
    # vector search prefers "Refunds", then "Refunds > Partial"; only the second has "charge"
    retriever = HybridRetriever(db, StubEmbedder(axis(0)))

    results = retriever.search("charge", k=4)

    assert headings(results)[0] == "Refunds > Partial"
    assert results[0].score == pytest.approx(1 / 62 + 1 / 61)


def test_hybrid_includes_keyword_only_matches(db):
    # the query vector points at Webhooks; "evidence" only matches Disputes
    results = HybridRetriever(db, StubEmbedder(axis(2)), candidates=1).search("evidence", k=5)

    assert set(headings(results)) == {"Webhooks", "Disputes"}


def test_hybrid_falls_back_to_vector_results_when_no_keyword_matches(db):
    results = HybridRetriever(db, StubEmbedder(axis(2))).search("zzz", k=2)

    assert headings(results)[0] == "Webhooks"
    assert results[0].score == pytest.approx(1 / 61)


def test_reranker_reorders_the_candidates(db):
    first_stage = VectorRetriever(db, StubEmbedder(axis(2)))
    assert headings(first_stage.search("evidence about", k=1)) == ["Webhooks"]

    results = RerankedRetriever(first_stage, FakeReranker()).search("evidence about", k=2)

    assert headings(results)[0] == "Disputes"
    assert results[0].score == 2.0


def test_reranker_only_sees_the_candidates(db):
    first_stage = VectorRetriever(db, StubEmbedder(axis(2)))
    results = RerankedRetriever(first_stage, FakeReranker(), candidates=1).search(
        "refund evidence", k=5
    )

    assert headings(results) == ["Webhooks"]


def test_reranker_scores_the_heading_path_with_the_content(db):
    seen = []

    class Recorder(FakeReranker):
        def score(self, query, documents):
            seen.extend(documents)
            return super().score(query, documents)

    RerankedRetriever(VectorRetriever(db, StubEmbedder(axis(2))), Recorder(), candidates=1).search(
        "x"
    )

    assert seen == ["Webhooks\n\nReceive event notifications."]


def test_empty_database_gives_no_results(conn):
    embedder = FakeEmbedder()
    assert VectorRetriever(conn, embedder).search("refund") == []
    assert HybridRetriever(conn, embedder).search("refund") == []
    assert RerankedRetriever(HybridRetriever(conn, embedder), FakeReranker()).search("refund") == []


@pytest.fixture(scope="module")
def reranker():
    pytest.importorskip("sentence_transformers")
    from copilot.retrieval import LocalReranker

    return LocalReranker()


@pytest.mark.slow
def test_real_reranker_prefers_the_relevant_document(reranker):
    scores = reranker.score(
        "How do I give a customer their money back?",
        [
            "Webhooks\n\nRegister an endpoint to receive event notifications.",
            "Refunds\n\nTo refund a payment, create a Refund for the charge.",
        ],
    )
    assert len(scores) == 2
    assert all(isinstance(score, float) for score in scores)
    assert scores[1] > scores[0]


@pytest.mark.slow
def test_real_reranker_with_no_documents(reranker):
    assert reranker.score("anything", []) == []
