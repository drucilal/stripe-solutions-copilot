"""Postgres connection and schema for the retrieval index.

Run from agent/ to create the tables:

    uv run python -m copilot.db
"""

import os
from pathlib import Path

import psycopg
from pgvector.psycopg import register_vector

# same as docker-compose.yml and .env.example
LOCAL_URL = "postgresql://copilot:copilot@localhost:5432/copilot"
SCHEMA_FILE = Path(__file__).with_name("schema.sql")

VECTOR_INDEX = """
CREATE INDEX IF NOT EXISTS chunks_embedding_idx
    ON chunks USING hnsw (embedding vector_cosine_ops)
"""


def database_url() -> str:
    return os.environ.get("DATABASE_URL", LOCAL_URL)


def connect(url: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(url or database_url(), autocommit=True)
    # register_vector looks the type up, so the extension has to exist first
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(conn)
    conn.autocommit = False
    return conn


def apply_schema(conn: psycopg.Connection) -> None:
    conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))


def create_vector_index(conn: psycopg.Connection) -> None:
    """Build the HNSW index. Kept out of schema.sql so it can run after the bulk load."""
    conn.execute(VECTOR_INDEX)


def main() -> None:
    with connect() as conn:
        apply_schema(conn)
        conn.commit()
        tables = conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        ).fetchall()
    print("tables:", ", ".join(name for (name,) in tables))


if __name__ == "__main__":
    main()
