"""Search over the stored chunks: vector, hybrid, and hybrid with a reranker."""

from dataclasses import dataclass, replace
from typing import Protocol

import psycopg
from pgvector import Vector

from copilot.embed import Embedder, document_text

CANDIDATES = 50
RRF_K = 60
# pgvector's HNSW scan returns at most ef_search rows, and the default of 40 is
# fewer than the 50 candidates the hybrid search asks for
EF_SEARCH = 100

# ts_rank weights for the labels D, C, B, A. The heading path is A, the content is B.
HEADING_WEIGHTED = (0.1, 0.2, 0.4, 1.0)
HEADING_UNWEIGHTED = (0.1, 0.2, 0.4, 0.4)

COLUMNS = "c.id, d.url, c.source_url, c.heading_path, c.content"


@dataclass(frozen=True)
class SearchResult:
    chunk_id: int
    page_url: str
    source_url: str
    heading_path: str
    content: str
    score: float


class Retriever(Protocol):
    def search(self, query: str, k: int = 5) -> list[SearchResult]: ...


class Reranker(Protocol):
    model_name: str

    def score(self, query: str, documents: list[str]) -> list[float]: ...


def vector_search(
    conn: psycopg.Connection, embedding: list[float], limit: int
) -> list[SearchResult]:
    """Nearest chunks by cosine distance. The score is cosine similarity."""
    vector = Vector(embedding)
    with conn.transaction():
        conn.execute(f"SET LOCAL hnsw.ef_search = {max(EF_SEARCH, limit)}")
        rows = conn.execute(
            f"""
            SELECT {COLUMNS}, 1 - (c.embedding <=> %s) AS score
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            ORDER BY c.embedding <=> %s
            LIMIT %s
            """,
            (vector, vector, limit),
        ).fetchall()
    return [SearchResult(*row) for row in rows]


def keyword_search(
    conn: psycopg.Connection,
    query: str,
    limit: int,
    *,
    match_all: bool = False,
    weights: tuple[float, float, float, float] = HEADING_WEIGHTED,
    normalization: int = 0,
) -> list[SearchResult]:
    """Chunks matching the query words in search_tsv, best ts_rank first.

    plainto_tsquery joins the words with AND, which finds nothing for most
    full-sentence questions, so by default the ANDs are turned into ORs.
    """
    tsquery = "plainto_tsquery('english', %s)"
    if not match_all:
        tsquery = f"replace({tsquery}::text, '&', '|')::tsquery"
    with conn.transaction():
        rows = conn.execute(
            f"""
            SELECT {COLUMNS}, ts_rank(%s::float4[], c.search_tsv, query.q, %s) AS score
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            CROSS JOIN (SELECT {tsquery} AS q) AS query
            WHERE c.search_tsv @@ query.q
            ORDER BY score DESC, c.id
            LIMIT %s
            """,
            (list(weights), normalization, query, limit),
        ).fetchall()
    return [SearchResult(*row) for row in rows]


def reciprocal_rank_fusion(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Merge ranked lists of ids. Each list adds 1 / (k + rank) to an id's score.

    Ties keep the order in which the ids were first seen.
    """
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


class VectorRetriever:
    def __init__(self, conn: psycopg.Connection, embedder: Embedder) -> None:
        self.conn = conn
        self.embedder = embedder

    def search(self, query: str, k: int = 5) -> list[SearchResult]:
        return vector_search(self.conn, self.embedder.embed_query(query), k)


class HybridRetriever:
    def __init__(
        self,
        conn: psycopg.Connection,
        embedder: Embedder,
        *,
        candidates: int = CANDIDATES,
        rrf_k: int = RRF_K,
        match_all: bool = False,
        weights: tuple[float, float, float, float] = HEADING_WEIGHTED,
        normalization: int = 0,
    ) -> None:
        self.conn = conn
        self.embedder = embedder
        self.candidates = candidates
        self.rrf_k = rrf_k
        self.match_all = match_all
        self.weights = weights
        self.normalization = normalization

    def search(self, query: str, k: int = 5) -> list[SearchResult]:
        by_vector = vector_search(self.conn, self.embedder.embed_query(query), self.candidates)
        by_keyword = keyword_search(
            self.conn,
            query,
            self.candidates,
            match_all=self.match_all,
            weights=self.weights,
            normalization=self.normalization,
        )
        found = {result.chunk_id: result for result in by_vector + by_keyword}
        fused = reciprocal_rank_fusion(
            [[r.chunk_id for r in by_vector], [r.chunk_id for r in by_keyword]], self.rrf_k
        )
        return [replace(found[chunk_id], score=score) for chunk_id, score in fused[:k]]


class RerankedRetriever:
    def __init__(self, first_stage: Retriever, reranker: Reranker, *, candidates: int = CANDIDATES):
        self.first_stage = first_stage
        self.reranker = reranker
        self.candidates = candidates

    def search(self, query: str, k: int = 5) -> list[SearchResult]:
        results = self.first_stage.search(query, self.candidates)
        if not results:
            return []
        texts = [document_text(r.heading_path, r.content) for r in results]
        scores = self.reranker.score(query, texts)
        # sorted() is stable, so equal scores keep the first-stage order
        ranked = sorted(zip(results, scores, strict=True), key=lambda pair: -pair[1])
        return [replace(result, score=float(score)) for result, score in ranked[:k]]


RERANKER_NAME = "cross-encoder/ms-marco-MiniLM-L6-v2"


class LocalReranker:
    """A sentence-transformers cross-encoder running on this machine."""

    def __init__(self, model_name: str = RERANKER_NAME, batch_size: int = 32) -> None:
        # imported here so the rest of the module works without PyTorch installed
        from sentence_transformers import CrossEncoder

        self.model_name = model_name
        self.batch_size = batch_size
        self._model = CrossEncoder(model_name)

    def score(self, query: str, documents: list[str]) -> list[float]:
        if not documents:
            return []
        pairs = [(query, document) for document in documents]
        scores = self._model.predict(pairs, batch_size=self.batch_size, show_progress_bar=False)
        return scores.tolist()
