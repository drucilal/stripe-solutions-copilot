"""Loader tests, using the fake embedder and the test database."""

import hashlib
import json
from dataclasses import asdict

import pytest
from fakes import FakeEmbedder
from pgvector import Vector

from copilot.ingest.download import ManifestRecord
from copilot.ingest.load import Page, load_pages, read_pages

REFUNDS = """\
# Refunds

Refund a payment to return money to the customer.

## Partial refunds

Refund part of a charge by passing an amount.
"""

WEBHOOKS = """\
# Webhooks

Register an endpoint to receive event notifications.
"""


def page(name: str, text: str) -> Page:
    record = ManifestRecord(
        url=f"https://docs.stripe.com/{name}.md",
        fetched_at="2026-12-07T21:00:00+00:00",
        status="ok",
        title=name.title(),
        section="Docs",
        description="",
        path=f"pages/{name}.md",
        sha256=hashlib.sha256(text.encode()).hexdigest(),
        bytes=len(text.encode()),
        attempts=1,
        error=None,
    )
    return Page(record, text)


class CountingEmbedder(FakeEmbedder):
    def __init__(self):
        self.embedded = 0

    def embed_documents(self, texts):
        self.embedded += len(texts)
        return super().embed_documents(texts)


def rows(conn, sql):
    return conn.execute(sql).fetchall()


def test_loads_documents_and_chunks(conn):
    anchors = {"https://docs.stripe.com/refunds.md": {"partial-refunds"}}

    result = load_pages(conn, [page("refunds", REFUNDS)], FakeEmbedder(), anchors=anchors)

    assert (result.loaded, result.skipped, result.removed, result.chunks) == (1, 0, 0, 2)
    assert rows(conn, "SELECT url, path, title, section FROM documents") == [
        ("https://docs.stripe.com/refunds.md", "pages/refunds.md", "Refunds", "Docs")
    ]
    chunks = rows(
        conn,
        "SELECT chunk_index, heading_path, source_url, embedding_model, token_count "
        "FROM chunks ORDER BY chunk_index",
    )
    assert chunks == [
        (0, "Refunds", "https://docs.stripe.com/refunds", "fake", 11),
        (
            1,
            "Refunds > Partial refunds",
            "https://docs.stripe.com/refunds#partial-refunds",
            "fake",
            12,
        ),
    ]
    (content,) = conn.execute("SELECT content FROM chunks WHERE chunk_index = 1").fetchone()
    assert content.startswith("## Partial refunds")


def test_fetch_date_and_hash_come_from_the_manifest(conn):
    refunds = page("refunds", REFUNDS)
    load_pages(conn, [refunds], FakeEmbedder())
    sha256, fetched_at = conn.execute("SELECT sha256, fetched_at FROM documents").fetchone()
    assert sha256 == refunds.record.sha256
    assert fetched_at.isoformat() == "2026-12-07T21:00:00+00:00"


def test_the_heading_path_is_embedded_with_the_content(conn):
    fake = FakeEmbedder()
    load_pages(conn, [page("refunds", REFUNDS)], fake)
    (stored,) = conn.execute("SELECT embedding FROM chunks WHERE chunk_index = 1").fetchone()
    expected = fake.embed_documents(
        [
            "Refunds > Partial refunds\n\n## Partial refunds\n\nRefund part of a charge by passing an amount."
        ]
    )[0]
    assert stored.to_list() == pytest.approx(expected, abs=1e-6)


def test_second_run_skips_everything(conn):
    pages = [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)]
    embedder = CountingEmbedder()
    load_pages(conn, pages, embedder)
    before = rows(conn, "SELECT id, document_id, chunk_index FROM chunks ORDER BY id")
    embedded = embedder.embedded

    result = load_pages(conn, pages, embedder)

    assert (result.loaded, result.skipped, result.chunks) == (0, 2, 0)
    assert embedder.embedded == embedded
    assert rows(conn, "SELECT id, document_id, chunk_index FROM chunks ORDER BY id") == before


def test_changed_page_is_replaced_and_others_are_left_alone(conn):
    load_pages(conn, [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)], FakeEmbedder())
    webhook_ids = rows(
        conn,
        "SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.title = 'Webhooks'",
    )

    changed = page("refunds", "# Refunds\n\nNew text about refunds.\n")
    result = load_pages(conn, [changed, page("webhooks", WEBHOOKS)], FakeEmbedder())

    assert (result.loaded, result.skipped) == (1, 1)
    assert rows(conn, "SELECT count(*) FROM documents") == [(2,)]
    refund_chunks = rows(
        conn,
        "SELECT c.content FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.title = 'Refunds'",
    )
    assert refund_chunks == [("# Refunds\n\nNew text about refunds.",)]
    assert (
        rows(
            conn,
            "SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id WHERE d.title = 'Webhooks'",
        )
        == webhook_ids
    )


def test_page_no_longer_listed_is_removed(conn):
    load_pages(conn, [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)], FakeEmbedder())

    result = load_pages(conn, [page("refunds", REFUNDS)], FakeEmbedder())

    assert result.removed == 1
    assert rows(conn, "SELECT title FROM documents") == [("Refunds",)]
    assert rows(conn, "SELECT count(DISTINCT document_id) FROM chunks") == [(1,)]


def test_partial_run_does_not_remove_other_pages(conn):
    load_pages(conn, [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)], FakeEmbedder())

    result = load_pages(conn, [page("refunds", REFUNDS)], FakeEmbedder(), prune=False)

    assert result.removed == 0
    assert rows(conn, "SELECT count(*) FROM documents") == [(2,)]


def test_rebuild_embeds_everything_again(conn):
    pages = [page("refunds", REFUNDS)]
    embedder = CountingEmbedder()
    load_pages(conn, pages, embedder)

    result = load_pages(conn, pages, embedder, rebuild=True)

    assert (result.loaded, result.skipped) == (1, 0)
    assert embedder.embedded == 4
    assert rows(conn, "SELECT count(*) FROM chunks") == [(2,)]


def test_switching_embedding_model_reloads_the_page(conn):
    pages = [page("refunds", REFUNDS)]
    load_pages(conn, pages, FakeEmbedder())
    other = FakeEmbedder()
    other.model_name = "other-model"

    result = load_pages(conn, pages, other)

    assert result.loaded == 1
    assert rows(conn, "SELECT DISTINCT embedding_model FROM chunks") == [("other-model",)]


def test_embedder_with_the_wrong_vector_size_is_refused(conn):
    wrong = FakeEmbedder()
    wrong.dimension = 768
    with pytest.raises(ValueError, match="768"):
        load_pages(conn, [page("refunds", REFUNDS)], wrong)
    assert rows(conn, "SELECT count(*) FROM documents") == [(0,)]


def test_failure_keeps_earlier_pages_and_leaves_no_partial_page(conn):
    class FailsOnWebhooks(FakeEmbedder):
        def embed_documents(self, texts):
            if any("Webhooks" in text for text in texts):
                raise RuntimeError("model crashed")
            return super().embed_documents(texts)

    with pytest.raises(RuntimeError):
        load_pages(conn, [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)], FailsOnWebhooks())
    conn.rollback()

    assert rows(conn, "SELECT title FROM documents") == [("Refunds",)]
    assert rows(conn, "SELECT count(*) FROM chunks") == [(2,)]


def test_nearest_chunk_to_a_query_is_the_relevant_one(conn):
    fake = FakeEmbedder()
    load_pages(conn, [page("refunds", REFUNDS), page("webhooks", WEBHOOKS)], fake)

    query = Vector(fake.embed_query("refund part of a charge"))
    (heading_path,) = conn.execute(
        "SELECT heading_path FROM chunks ORDER BY embedding <=> %s LIMIT 1", (query,)
    ).fetchone()

    assert heading_path == "Refunds > Partial refunds"


def test_read_pages_uses_the_manifest_and_skips_failed_downloads(tmp_path):
    ok = page("refunds", REFUNDS).record
    failed = ManifestRecord(
        url="https://docs.stripe.com/gone.md",
        fetched_at="2026-12-07T21:00:00+00:00",
        status="failed",
        title="Gone",
        section="Docs",
        description="",
        path=None,
        sha256=None,
        bytes=None,
        attempts=3,
        error="HTTP 503",
    )
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages/refunds.md").write_text(REFUNDS, encoding="utf-8")
    lines = [json.dumps(asdict(record)) for record in (ok, failed)]
    (tmp_path / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    pages = read_pages(tmp_path)

    assert [(p.record.url, p.text) for p in pages] == [
        ("https://docs.stripe.com/refunds.md", REFUNDS)
    ]
