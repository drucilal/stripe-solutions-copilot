"""Stand-ins for slow dependencies."""

import hashlib
import math


class FakeEmbedder:
    """Counts words into 384 buckets, so texts that share words get similar vectors."""

    model_name = "fake"
    dimension = 384

    def count_tokens(self, text: str) -> int:
        return len(text.split())

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for word in text.lower().split():
            # hashlib, not hash(): Python salts hash() differently on every run
            bucket = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big")
            vector[bucket % self.dimension] += 1.0
        length = math.sqrt(sum(v * v for v in vector)) or 1.0
        return [v / length for v in vector]


class FakeReranker:
    """Scores a document by how many of the query's words it contains."""

    model_name = "fake-reranker"

    def score(self, query: str, documents: list[str]) -> list[float]:
        words = set(query.lower().split())
        return [float(len(words & set(document.lower().split()))) for document in documents]
