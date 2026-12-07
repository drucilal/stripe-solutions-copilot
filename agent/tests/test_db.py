"""Schema tests. These need the Postgres from docker-compose.yml to be running."""

import os
from datetime import UTC, datetime

import psycopg
import pytest
from pgvector import Vector

from copilot.db import apply_schema, connect, create_vector_index, database_url

TEST_DB = "copilot_test"


def axis(i: int) -> Vector:
    """A 384-number vector pointing along one axis, so distances are easy to reason about."""
    values = [0.0] * 384
    values[i] = 1.0
    return Vector(values)


@pytest.fixture(scope="session")
def test_db_url():
    try:
        admin = psycopg.connect(database_url(), autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Postgres is not running: {exc}")

    admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB}")
    admin.execute(f"CREATE DATABASE {TEST_DB}")
    yield database_url().rsplit("/", 1)[0] + f"/{TEST_DB}"
    admin.execute(f"DROP DATABASE {TEST_DB}")
    admin.close()


@pytest.fixture
def conn(test_db_url):
    conn = connect(test_db_url)
    apply_schema(conn)
    conn.commit()
    yield conn
    # tests never commit, so this leaves the tables empty for the next one
    conn.rollback()
    conn.close()


def add_document(conn, url="https://docs.stripe.com/payouts.md") -> int:
    row = conn.execute(
        """
        INSERT INTO documents (url, path, title, section, sha256, fetched_at)
        VALUES (%s, 'pages/payouts.md', 'Payouts', 'Docs', 'abc', %s)
        RETURNING id
        """,
        (url, datetime(2026, 1, 1, tzinfo=UTC)),
    ).fetchone()
    return row[0]


def add_chunk(conn, document_id, index, embedding, heading_path="Payouts", content="Some text."):
    conn.execute(
        """
        INSERT INTO chunks (document_id, chunk_index, heading_path, content, token_count,
                            source_url, embedding, embedding_model)
        VALUES (%s, %s, %s, %s, 3, 'https://docs.stripe.com/payouts', %s, 'test-model')
        """,
        (document_id, index, heading_path, content, embedding),
    )


def test_schema_can_be_applied_twice(conn):
    apply_schema(conn)
    tables = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
    ).fetchall()
    assert tables == [("chunks",), ("documents",)]


def test_nearest_neighbours_by_cosine_distance(conn):
    doc = add_document(conn)
    add_chunk(conn, doc, 0, axis(0), content="zero")
    add_chunk(conn, doc, 1, axis(1), content="one")
    add_chunk(conn, doc, 2, Vector([0.9, 0.1] + [0.0] * 382), content="near zero")

    rows = conn.execute(
        "SELECT content, embedding <=> %s AS distance FROM chunks ORDER BY distance LIMIT 2",
        (axis(0),),
    ).fetchall()

    assert [content for content, _ in rows] == ["zero", "near zero"]
    assert rows[0][1] == pytest.approx(0.0)


def test_embedding_comes_back_as_a_vector(conn):
    doc = add_document(conn)
    add_chunk(conn, doc, 0, axis(5))
    (embedding,) = conn.execute("SELECT embedding FROM chunks").fetchone()
    assert len(embedding.to_list()) == 384
    assert embedding.to_list()[5] == 1.0


def test_embedding_of_the_wrong_size_is_rejected(conn):
    doc = add_document(conn)
    with pytest.raises(psycopg.errors.DataException, match="expected 384 dimensions"):
        add_chunk(conn, doc, 0, Vector([1.0, 2.0, 3.0]))


def keyword_search(conn, query):
    return conn.execute(
        """
        SELECT content
        FROM chunks, websearch_to_tsquery('english', %s) AS query
        WHERE search_tsv @@ query
        ORDER BY ts_rank(search_tsv, query) DESC, chunk_index
        """,
        (query,),
    ).fetchall()


def test_keyword_search_matches_content_and_heading_path(conn):
    doc = add_document(conn)
    add_chunk(conn, doc, 0, axis(0), heading_path="Payouts > Schedule", content="Runs daily.")
    add_chunk(conn, doc, 1, axis(1), heading_path="Refunds", content="Returns money to a card.")

    assert keyword_search(conn, "card") == [("Returns money to a card.",)]
    # "schedule" is only in the heading path, not in the content
    assert keyword_search(conn, "schedule") == [("Runs daily.",)]
    # stemming: "refunding" finds the "Refunds" heading
    assert keyword_search(conn, "refunding") == [("Returns money to a card.",)]
    assert keyword_search(conn, "webhook") == []


def test_heading_match_ranks_above_body_match(conn):
    doc = add_document(conn)
    add_chunk(conn, doc, 0, axis(0), heading_path="Guide", content="Mentions disputes once.")
    add_chunk(conn, doc, 1, axis(1), heading_path="Disputes", content="How they work.")

    assert keyword_search(conn, "disputes") == [("How they work.",), ("Mentions disputes once.",)]


def test_deleting_a_document_deletes_its_chunks(conn):
    doc = add_document(conn)
    other = add_document(conn, url="https://docs.stripe.com/refunds.md")
    add_chunk(conn, doc, 0, axis(0))
    add_chunk(conn, doc, 1, axis(1))
    add_chunk(conn, other, 0, axis(2))

    conn.execute("DELETE FROM documents WHERE id = %s", (doc,))

    assert conn.execute("SELECT document_id FROM chunks").fetchall() == [(other,)]


def test_document_url_is_unique(conn):
    add_document(conn)
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_document(conn)


def test_chunk_position_is_unique_within_a_document(conn):
    doc = add_document(conn)
    add_chunk(conn, doc, 0, axis(0))
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_chunk(conn, doc, 0, axis(1))


def test_chunk_needs_an_existing_document(conn):
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add_chunk(conn, 999_999, 0, axis(0))


def test_vector_index_is_used_for_nearest_neighbour_queries(conn):
    doc = add_document(conn)
    for i in range(20):
        add_chunk(conn, doc, i, axis(i))
    create_vector_index(conn)
    create_vector_index(conn)

    # with 20 rows the planner would rather scan the table, so take that option away
    conn.execute("SET LOCAL enable_seqscan = off")
    plan = conn.execute(
        "EXPLAIN SELECT id FROM chunks ORDER BY embedding <=> %s LIMIT 5", (axis(3),)
    ).fetchall()

    assert "chunks_embedding_idx" in "\n".join(line for (line,) in plan)
