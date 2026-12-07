"""Downloader tests. Nothing here touches the network."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from copilot.ingest.download import (
    DocEntry,
    ManifestRecord,
    download_pages,
    load_manifest,
    normalize_url,
    parse_llms_txt,
    relative_path_for,
    should_skip,
)

# Hand-written sample in the shape of llms.txt. Not copied from Stripe's docs.
SAMPLE_INDEX = """\
# Example Docs

Intro prose with a [prose link](https://docs.stripe.com/intro.md#part) in it.

## Payments

- [Alpha](https://docs.stripe.com/alpha.md): First page.
- [Beta](https://docs.stripe.com/pay/beta.md)
- [Alpha again](https://docs.stripe.com/alpha.md#anchor): Duplicate of Alpha.
- [No suffix](https://docs.stripe.com/pay/gamma): Needs .md added.

### Cards

- [Delta](https://docs.stripe.com/cards/delta.md): Has a colon: inside.

## Elsewhere

- [Marketing](https://stripe.com/pricing): Not a docs page.
- [Dashboard](https://dashboard.stripe.com/settings.md): Wrong host.
- [Plain http](http://docs.stripe.com/insecure.md): Wrong scheme.
"""


def test_parse_keeps_only_docs_pages_in_order():
    urls = [entry.url for entry in parse_llms_txt(SAMPLE_INDEX)]
    assert urls == [
        "https://docs.stripe.com/intro.md",
        "https://docs.stripe.com/alpha.md",
        "https://docs.stripe.com/pay/beta.md",
        "https://docs.stripe.com/pay/gamma.md",
        "https://docs.stripe.com/cards/delta.md",
    ]


def test_parse_reads_title_description_and_section():
    entries = {entry.url: entry for entry in parse_llms_txt(SAMPLE_INDEX)}

    alpha = entries["https://docs.stripe.com/alpha.md"]
    assert alpha == DocEntry(
        url="https://docs.stripe.com/alpha.md",
        title="Alpha",
        description="First page.",
        section="Payments",
    )
    assert entries["https://docs.stripe.com/pay/beta.md"].description == ""
    delta = entries["https://docs.stripe.com/cards/delta.md"]
    assert delta.section == "Payments > Cards"
    assert delta.description == "Has a colon: inside."
    intro = entries["https://docs.stripe.com/intro.md"]
    assert (intro.title, intro.section, intro.description) == ("prose link", "", "")


def test_parse_duplicate_keeps_first_occurrence():
    entries = parse_llms_txt(SAMPLE_INDEX)
    alphas = [entry for entry in entries if entry.url.endswith("/alpha.md")]
    assert [entry.title for entry in alphas] == ["Alpha"]


def test_parse_empty_text():
    assert parse_llms_txt("") == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://docs.stripe.com/a.md", "https://docs.stripe.com/a.md"),
        ("https://docs.stripe.com/a.md#frag", "https://docs.stripe.com/a.md"),
        ("https://docs.stripe.com/a?x=1", "https://docs.stripe.com/a.md"),
        ("https://docs.stripe.com/a/", "https://docs.stripe.com/a.md"),
        ("https://DOCS.stripe.com/a.md", "https://docs.stripe.com/a.md"),
        ("https://docs.stripe.com/", None),
        ("https://stripe.com/a.md", None),
        ("https://docs.stripe.com.evil.example/a.md", None),
        ("http://docs.stripe.com/a.md", None),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_relative_path_mirrors_url():
    assert relative_path_for("https://docs.stripe.com/pay/beta.md") == Path("pages/pay/beta.md")


def test_relative_path_rejects_traversal():
    with pytest.raises(ValueError, match="Unsafe"):
        relative_path_for("https://docs.stripe.com/../../etc/passwd.md")


ALPHA = DocEntry("https://docs.stripe.com/alpha.md", "Alpha", "First page.", "Payments")
BETA = DocEntry("https://docs.stripe.com/pay/beta.md", "Beta", "", "Payments")


def record_for(entry: DocEntry, *, status: str = "ok") -> ManifestRecord:
    ok = status == "ok"
    return ManifestRecord(
        url=entry.url,
        fetched_at="2026-01-01T00:00:00+00:00",
        status=status,
        title=entry.title,
        section=entry.section,
        description=entry.description,
        path=relative_path_for(entry.url).as_posix() if ok else None,
        sha256="0" * 64 if ok else None,
        bytes=3 if ok else None,
        attempts=1 if ok else 3,
        error=None if ok else "HTTP 503",
    )


def put_file(out_dir: Path, entry: DocEntry, text: str = "old") -> Path:
    target = out_dir / relative_path_for(entry.url)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def test_skip_when_recorded_and_file_present(tmp_path):
    put_file(tmp_path, ALPHA)
    assert should_skip(ALPHA, {ALPHA.url: record_for(ALPHA)}, tmp_path, refresh=False)


def test_no_skip_on_first_run(tmp_path):
    assert not should_skip(ALPHA, {}, tmp_path, refresh=False)


def test_no_skip_when_file_was_deleted(tmp_path):
    assert not should_skip(ALPHA, {ALPHA.url: record_for(ALPHA)}, tmp_path, refresh=False)


def test_no_skip_when_file_exists_but_is_not_in_manifest(tmp_path):
    put_file(tmp_path, ALPHA)
    assert not should_skip(ALPHA, {}, tmp_path, refresh=False)


def test_no_skip_when_last_attempt_failed(tmp_path):
    previous = {ALPHA.url: record_for(ALPHA, status="failed")}
    assert not should_skip(ALPHA, previous, tmp_path, refresh=False)


def test_no_skip_when_refresh_requested(tmp_path):
    put_file(tmp_path, ALPHA)
    assert not should_skip(ALPHA, {ALPHA.url: record_for(ALPHA)}, tmp_path, refresh=True)


class FakeDocs:
    """Fake server. Replies for a URL are used in order; the last one repeats."""

    def __init__(self, responses: dict[str, list[tuple[int, str, str]]]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        replies = self.responses[url]
        status, content_type, body = replies[min(self.calls.count(url), len(replies)) - 1]
        return httpx.Response(status, headers={"content-type": content_type}, text=body)


MD = "text/markdown; charset=utf-8"


def run_download(server: FakeDocs, entries, out_dir, **kwargs):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(server.handler)) as client:
            return await download_pages(entries, out_dir, client, sleep=fake_sleep, **kwargs)

    return asyncio.run(go()), sleeps


def test_download_writes_page_and_manifest(tmp_path):
    server = FakeDocs({ALPHA.url: [(200, MD, "# Alpha\n")]})

    result, _ = run_download(server, [ALPHA], tmp_path)

    assert (tmp_path / "pages/alpha.md").read_text(encoding="utf-8") == "# Alpha\n"
    assert [record.url for record in result.fetched] == [ALPHA.url]

    lines = (tmp_path / "manifest.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    assert len(lines) == 1
    assert record["url"] == ALPHA.url
    assert record["fetched_at"].endswith("+00:00")
    assert record["status"] == "ok"
    assert record["path"] == "pages/alpha.md"
    assert record["bytes"] == len(b"# Alpha\n")


def test_second_run_skips_and_makes_no_request(tmp_path):
    server = FakeDocs({ALPHA.url: [(200, MD, "# Alpha\n")]})
    run_download(server, [ALPHA], tmp_path)
    first = load_manifest(tmp_path / "manifest.jsonl")[ALPHA.url]

    result, _ = run_download(server, [ALPHA], tmp_path)

    assert len(server.calls) == 1
    assert [record.url for record in result.skipped] == [ALPHA.url]
    assert result.fetched == []
    assert load_manifest(tmp_path / "manifest.jsonl")[ALPHA.url] == first


def test_refresh_fetches_again_and_overwrites(tmp_path):
    server = FakeDocs({ALPHA.url: [(200, MD, "v1"), (200, MD, "v2")]})
    run_download(server, [ALPHA], tmp_path)

    result, _ = run_download(server, [ALPHA], tmp_path, refresh=True)

    assert len(server.calls) == 2
    assert (tmp_path / "pages/alpha.md").read_text(encoding="utf-8") == "v2"
    assert len(result.fetched) == 1


def test_temporary_failure_is_retried_then_succeeds(tmp_path):
    server = FakeDocs({ALPHA.url: [(503, MD, ""), (429, MD, ""), (200, MD, "ok")]})

    result, sleeps = run_download(server, [ALPHA], tmp_path)

    assert len(server.calls) == 3
    assert sleeps == [1.0, 2.0]
    assert result.failed == []
    assert result.fetched[0].attempts == 3


def test_gives_up_after_two_retries_and_reports_failure(tmp_path):
    server = FakeDocs({ALPHA.url: [(503, MD, "")], BETA.url: [(200, MD, "# Beta\n")]})

    result, _ = run_download(server, [ALPHA, BETA], tmp_path)

    assert server.calls.count(ALPHA.url) == 3
    assert [record.url for record in result.failed] == [ALPHA.url]
    assert result.failed[0].error == "HTTP 503"
    assert [record.url for record in result.fetched] == [BETA.url]
    assert not (tmp_path / "pages/alpha.md").exists()

    manifest = load_manifest(tmp_path / "manifest.jsonl")
    assert manifest[ALPHA.url].status == "failed"
    assert manifest[ALPHA.url].path is None


def test_failed_page_is_tried_again_on_next_run(tmp_path):
    server = FakeDocs({ALPHA.url: [(503, MD, ""), (503, MD, ""), (503, MD, ""), (200, MD, "ok")]})
    run_download(server, [ALPHA], tmp_path)

    result, _ = run_download(server, [ALPHA], tmp_path)

    assert [record.url for record in result.fetched] == [ALPHA.url]


def test_missing_page_is_not_retried(tmp_path):
    server = FakeDocs({ALPHA.url: [(404, "text/html", "<html>Not found</html>")]})

    result, sleeps = run_download(server, [ALPHA], tmp_path)

    assert len(server.calls) == 1
    assert sleeps == []
    assert result.failed[0].error == "HTTP 404"


def test_html_response_is_rejected_not_saved(tmp_path):
    server = FakeDocs({ALPHA.url: [(200, "text/html", "<html>login</html>")]})

    result, _ = run_download(server, [ALPHA], tmp_path)

    assert "content type" in result.failed[0].error
    assert not (tmp_path / "pages/alpha.md").exists()


def test_limited_run_keeps_earlier_records_and_drops_delisted_pages(tmp_path):
    server = FakeDocs({ALPHA.url: [(200, MD, "a")], BETA.url: [(200, MD, "b")]})
    run_download(server, [ALPHA, BETA], tmp_path)

    run_download(server, [ALPHA], tmp_path, known_urls={ALPHA.url, BETA.url})
    assert set(load_manifest(tmp_path / "manifest.jsonl")) == {ALPHA.url, BETA.url}

    run_download(server, [ALPHA], tmp_path, known_urls={ALPHA.url})
    assert set(load_manifest(tmp_path / "manifest.jsonl")) == {ALPHA.url}
