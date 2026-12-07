"""Chunk the downloaded docs, embed the chunks and store them in Postgres.

Run from agent/ with the database from docker-compose.yml up:

    uv run python -m copilot.ingest.load [--limit N] [--rebuild]
"""

import argparse
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import psycopg
from pgvector import Vector

from copilot.db import apply_schema, connect, create_vector_index
from copilot.embed import Embedder, document_text
from copilot.ingest.chunk import Chunk, chunk_page, linked_anchors
from copilot.ingest.download import DEFAULT_OUT_DIR, ManifestRecord, load_manifest

EMBEDDING_DIM = 384  # must match vector(384) in schema.sql


@dataclass(frozen=True)
class Page:
    record: ManifestRecord
    text: str


@dataclass
class LoadResult:
    loaded: int = 0
    skipped: int = 0
    removed: int = 0
    chunks: int = 0


def read_pages(data_dir: Path) -> list[Page]:
    records = load_manifest(data_dir / "manifest.jsonl").values()
    return [
        Page(r, (data_dir / r.path).read_text(encoding="utf-8"))
        for r in records
        if r.status == "ok"
    ]


def stored_state(conn: psycopg.Connection) -> dict[str, tuple[str, str | None]]:
    """What is already in the database: url -> (page hash, embedding model)."""
    rows = conn.execute(
        """
        SELECT d.url, d.sha256, max(c.embedding_model)
        FROM documents d
        LEFT JOIN chunks c ON c.document_id = d.id
        GROUP BY d.id
        """
    ).fetchall()
    return {url: (sha256, model) for url, sha256, model in rows}


def store_document(
    conn: psycopg.Connection,
    record: ManifestRecord,
    chunks: list[Chunk],
    vectors: list[list[float]],
    model_name: str,
) -> None:
    # deleting the old row takes its chunks with it (ON DELETE CASCADE)
    conn.execute("DELETE FROM documents WHERE url = %s", (record.url,))
    (document_id,) = conn.execute(
        """
        INSERT INTO documents (url, path, title, section, sha256, fetched_at)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id
        """,
        (
            record.url,
            record.path,
            record.title,
            record.section,
            record.sha256,
            datetime.fromisoformat(record.fetched_at),
        ),
    ).fetchone()

    rows = [
        (
            document_id,
            chunk.index,
            chunk.heading_path,
            chunk.content,
            chunk.token_count,
            chunk.source_url,
            Vector(vector),
            model_name,
        )
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO chunks (document_id, chunk_index, heading_path, content, token_count,
                                source_url, embedding, embedding_model)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            rows,
        )


def load_pages(
    conn: psycopg.Connection,
    pages: list[Page],
    embedder: Embedder,
    *,
    anchors: dict[str, set[str]] | None = None,
    rebuild: bool = False,
    prune: bool = True,
    on_progress=None,
) -> LoadResult:
    """Bring the database in line with `pages`.

    A page is skipped if its hash and the embedding model are unchanged. With
    prune, documents that are no longer in `pages` are deleted.
    """
    if embedder.dimension != EMBEDDING_DIM:
        raise ValueError(
            f"{embedder.model_name} makes {embedder.dimension}-dimension vectors, "
            f"but the chunks table stores {EMBEDDING_DIM}"
        )
    anchors = anchors or {}
    stored = stored_state(conn)
    conn.commit()  # end the read transaction so each page below gets its own
    result = LoadResult()

    for page in pages:
        record = page.record
        unchanged = stored.get(record.url) in (
            (record.sha256, embedder.model_name),
            (record.sha256, None),  # a page that produced no chunks
        )
        if unchanged and not rebuild:
            result.skipped += 1
        else:
            chunks = chunk_page(
                page.text,
                record.url,
                embedder.count_tokens,
                known_anchors=anchors.get(record.url, frozenset()),
            )
            texts = [document_text(c.heading_path, c.content) for c in chunks]
            vectors = embedder.embed_documents(texts)
            # one transaction per page: a crash never leaves a page half-written
            with conn.transaction():
                store_document(conn, record, chunks, vectors, embedder.model_name)
            result.loaded += 1
            result.chunks += len(chunks)
        if on_progress:
            on_progress(result)

    if prune:
        gone = sorted(set(stored) - {page.record.url for page in pages})
        if gone:
            with conn.transaction():
                conn.execute("DELETE FROM documents WHERE url = ANY(%s)", (gone,))
        result.removed = len(gone)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Load the downloaded docs into Postgres.")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--limit", type=int, help="only the first N pages")
    parser.add_argument("--rebuild", action="store_true", help="re-embed pages already loaded")
    args = parser.parse_args()

    from copilot.embed import LocalEmbedder

    pages = read_pages(args.data_dir)
    index_text = (args.data_dir / "llms.txt").read_text(encoding="utf-8")
    anchors = linked_anchors([page.text for page in pages] + [index_text])
    if args.limit is not None:
        pages = pages[: args.limit]

    started = time.perf_counter()
    embedder = LocalEmbedder()
    print(f"{len(pages)} pages, model {embedder.model_name}")

    def show(result: LoadResult) -> None:
        done = result.loaded + result.skipped
        if done % 50 == 0:
            print(f"  {done}/{len(pages)} pages, {result.chunks} chunks")

    with connect() as conn:
        apply_schema(conn)
        conn.commit()
        loaded_at = time.perf_counter()
        # with --limit the other pages are not "gone", so don't delete them
        result = load_pages(
            conn,
            pages,
            embedder,
            anchors=anchors,
            rebuild=args.rebuild,
            prune=args.limit is None,
            on_progress=show,
        )
        load_seconds = time.perf_counter() - loaded_at

        (has_index,) = conn.execute("SELECT to_regclass('chunks_embedding_idx')").fetchone()
        index_started = time.perf_counter()
        create_vector_index(conn)
        conn.commit()
        index_seconds = time.perf_counter() - index_started

        documents, chunks, table_size, index_size = conn.execute(
            """
            SELECT (SELECT count(*) FROM documents),
                   (SELECT count(*) FROM chunks),
                   pg_size_pretty(pg_total_relation_size('chunks')),
                   pg_size_pretty(pg_relation_size('chunks_embedding_idx'))
            """
        ).fetchone()

    print(
        f"loaded {result.loaded} pages ({result.chunks} chunks), skipped {result.skipped}, "
        f"removed {result.removed}, in {load_seconds:.1f}s"
    )
    if has_index is None:
        print(f"vector index built in {index_seconds:.1f}s")
    print(
        f"database now has {documents} documents and {chunks} chunks; "
        f"chunks table {table_size} including indexes, vector index {index_size}"
    )
    print(f"total {time.perf_counter() - started:.1f}s")


if __name__ == "__main__":
    main()
