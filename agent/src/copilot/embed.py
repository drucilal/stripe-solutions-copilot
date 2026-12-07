"""Text embedding behind a small interface, so the model can be swapped."""

from typing import Protocol

MODEL_NAME = "BAAI/bge-small-en-v1.5"
# bge models expect this instruction in front of queries, and nothing in front of documents
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class Embedder(Protocol):
    model_name: str
    dimension: int

    def count_tokens(self, text: str) -> int: ...

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def document_text(heading_path: str, content: str) -> str:
    """What gets embedded for a chunk: its heading path, then its content."""
    return f"{heading_path}\n\n{content}" if heading_path else content


class LocalEmbedder:
    """A sentence-transformers model running on this machine."""

    def __init__(
        self, model_name: str = MODEL_NAME, query_prefix: str = QUERY_PREFIX, batch_size: int = 32
    ) -> None:
        # imported here so the rest of the package works without PyTorch installed
        from sentence_transformers import SentenceTransformer
        from tokenizers import Tokenizer

        self.model_name = model_name
        self.query_prefix = query_prefix
        self.batch_size = batch_size
        self._model = SentenceTransformer(model_name)
        self.dimension = self._model.get_embedding_dimension()
        self.max_tokens = self._model.max_seq_length

        # encode() switches truncation on in the model's own tokenizer, which would cap
        # every count at max_tokens. Counting needs a copy that never truncates.
        self._counter = Tokenizer.from_str(self._model.tokenizer.backend_tokenizer.to_str())
        self._counter.no_truncation()
        self._counter.no_padding()

    def count_tokens(self, text: str) -> int:
        return len(self._counter.encode(text, add_special_tokens=False).ids)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._model.encode(
            texts, batch_size=self.batch_size, normalize_embeddings=True, show_progress_bar=False
        )
        return vectors.tolist()

    def embed_query(self, text: str) -> list[float]:
        vectors = self._model.encode(
            [text], prompt=self.query_prefix, normalize_embeddings=True, show_progress_bar=False
        )
        return vectors[0].tolist()
