"""Download the Stripe docs pages listed in llms.txt into data/stripe_docs/.

Run from agent/:

    uv run python -m copilot.ingest.download [--limit N] [--refresh]
"""

import argparse
import asyncio
import hashlib
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

LLMS_TXT_URL = "https://docs.stripe.com/llms.txt"
DOCS_HOST = "docs.stripe.com"
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_OUT_DIR = REPO_ROOT / "data" / "stripe_docs"

MAX_RETRIES = 2
BACKOFF_SECONDS = 1.0
USER_AGENT = "stripe-docs-downloader/0.1"

LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
LIST_ENTRY = re.compile(r"^\s*[-*]\s+\[([^\]]+)\]\((https?://[^)\s]+)\)(?::\s*(.*))?$")
HEADING = re.compile(r"^(#{2,3})\s+(.*?)\s*$")


@dataclass(frozen=True)
class DocEntry:
    url: str
    title: str
    description: str
    section: str


@dataclass(frozen=True)
class ManifestRecord:
    url: str
    fetched_at: str
    status: str  # "ok" or "failed"
    title: str
    section: str
    description: str
    path: str | None  # relative to the output directory
    sha256: str | None
    bytes: int | None
    attempts: int
    error: str | None


@dataclass
class RunResult:
    fetched: list[ManifestRecord]
    skipped: list[ManifestRecord]
    failed: list[ManifestRecord]


class FetchError(Exception):
    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


def normalize_url(url: str) -> str | None:
    """Return the .md URL for a docs page, or None if the link isn't a docs page."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != DOCS_HOST:
        return None
    path = parts.path.rstrip("/")
    if not path:
        return None
    if not path.endswith(".md"):
        path += ".md"
    return f"https://{DOCS_HOST}{path}"


def parse_llms_txt(text: str) -> list[DocEntry]:
    entries: dict[str, DocEntry] = {}
    h2 = h3 = ""

    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            if len(heading.group(1)) == 2:
                h2, h3 = heading.group(2), ""
            else:
                h3 = heading.group(2)
            continue

        section = f"{h2} > {h3}" if h3 else h2
        item = LIST_ENTRY.match(line)
        if item:
            links = [(item.group(1), item.group(2), item.group(3) or "")]
        else:
            links = [(title, url, "") for title, url in LINK.findall(line)]

        for title, raw_url, description in links:
            url = normalize_url(raw_url)
            # the same page is often linked more than once; first one wins
            if url is None or url in entries:
                continue
            entries[url] = DocEntry(url, title.strip(), description.strip(), section)

    return list(entries.values())


def relative_path_for(url: str) -> Path:
    segments = [s for s in urlsplit(url).path.split("/") if s]
    if not segments or any(s in (".", "..") or "\\" in s for s in segments):
        raise ValueError(f"Unsafe path in URL: {url}")
    return Path("pages", *segments)


def load_manifest(path: Path) -> dict[str, ManifestRecord]:
    if not path.exists():
        return {}
    records = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = ManifestRecord(**json.loads(line))
            records[record.url] = record
    return records


def write_manifest(path: Path, records: list[ManifestRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(asdict(r), ensure_ascii=False) + "\n" for r in records]
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(lines), encoding="utf-8")
    tmp.replace(path)


def should_skip(
    entry: DocEntry, previous: dict[str, ManifestRecord], out_dir: Path, *, refresh: bool
) -> bool:
    if refresh:
        return False
    record = previous.get(entry.url)
    if record is None or record.status != "ok" or record.path is None:
        return False
    return (out_dir / record.path).is_file()


async def get_markdown(client: httpx.AsyncClient, url: str) -> str:
    try:
        response = await client.get(url)
    except httpx.TransportError as exc:
        raise FetchError(f"{type(exc).__name__}: {exc}", retryable=True) from exc

    status = response.status_code
    if status == 429 or status >= 500:
        raise FetchError(f"HTTP {status}", retryable=True)
    if status != 200:
        raise FetchError(f"HTTP {status}", retryable=False)

    # error and login pages come back as HTML, sometimes with a 200
    content_type = response.headers.get("content-type", "")
    if not content_type.startswith(("text/markdown", "text/plain")):
        raise FetchError(f"unexpected content type {content_type!r}", retryable=False)
    return response.text


async def fetch_with_retries(client: httpx.AsyncClient, url: str, *, sleep=asyncio.sleep):
    """Returns (text, attempts, error). text is None if every attempt failed."""
    attempt = 1
    while True:
        try:
            return await get_markdown(client, url), attempt, None
        except FetchError as exc:
            if not exc.retryable or attempt > MAX_RETRIES:
                return None, attempt, str(exc)
        await sleep(BACKOFF_SECONDS * 2 ** (attempt - 1))
        attempt += 1


async def download_pages(
    entries: list[DocEntry],
    out_dir: Path,
    client: httpx.AsyncClient,
    *,
    refresh: bool = False,
    concurrency: int = 4,
    known_urls: set[str] | None = None,
    sleep=asyncio.sleep,
) -> RunResult:
    """Download entries into out_dir and rewrite the manifest.

    known_urls is everything currently in llms.txt. Records for pages outside
    this run are kept if they're still listed, so --limit doesn't wipe the
    manifest.
    """
    manifest_path = out_dir / "manifest.jsonl"
    previous = load_manifest(manifest_path)
    if known_urls is None:
        known_urls = {e.url for e in entries}
    records = {url: r for url, r in previous.items() if url in known_urls}

    result = RunResult([], [], [])
    semaphore = asyncio.Semaphore(concurrency)

    async def handle(entry: DocEntry) -> None:
        if should_skip(entry, previous, out_dir, refresh=refresh):
            result.skipped.append(previous[entry.url])
            return

        async with semaphore:
            text, attempts, error = await fetch_with_retries(client, entry.url, sleep=sleep)

        path = sha256 = size = None
        if text is not None:
            data = text.encode("utf-8")
            relative = relative_path_for(entry.url)
            target = out_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            path = relative.as_posix()
            sha256 = hashlib.sha256(data).hexdigest()
            size = len(data)

        record = ManifestRecord(
            url=entry.url,
            fetched_at=datetime.now(UTC).isoformat(timespec="seconds"),
            status="ok" if text is not None else "failed",
            title=entry.title,
            section=entry.section,
            description=entry.description,
            path=path,
            sha256=sha256,
            bytes=size,
            attempts=attempts,
            error=error,
        )
        records[entry.url] = record
        (result.fetched if text is not None else result.failed).append(record)

    try:
        await asyncio.gather(*(handle(e) for e in entries))
    finally:
        # in finally so Ctrl-C doesn't lose track of what was already downloaded
        write_manifest(manifest_path, sorted(records.values(), key=lambda r: r.url))
    return result


async def run(out_dir: Path, *, refresh: bool, limit: int | None, concurrency: int) -> int:
    started = time.perf_counter()
    async with httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT}, follow_redirects=True, timeout=30.0
    ) as client:
        index, _, error = await fetch_with_retries(client, LLMS_TXT_URL)
        if index is None:
            print(f"Could not fetch {LLMS_TXT_URL}: {error}", file=sys.stderr)
            return 1

        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "llms.txt").write_text(index, encoding="utf-8")

        all_entries = parse_llms_txt(index)
        entries = all_entries[:limit] if limit is not None else all_entries
        print(f"{len(all_entries)} pages listed, processing {len(entries)}")

        result = await download_pages(
            entries,
            out_dir,
            client,
            refresh=refresh,
            concurrency=concurrency,
            known_urls={e.url for e in all_entries},
        )

    elapsed = time.perf_counter() - started
    megabytes = sum(r.bytes or 0 for r in result.fetched) / 1_000_000
    print(
        f"fetched {len(result.fetched)} ({megabytes:.1f} MB), "
        f"skipped {len(result.skipped)}, failed {len(result.failed)}, "
        f"in {elapsed:.1f}s"
    )
    if not result.failed:
        return 0

    print(f"\nFailed downloads ({len(result.failed)}):")
    for r in sorted(result.failed, key=lambda r: r.url):
        print(f"  {r.url}  [{r.error}, {r.attempts} attempt(s)]")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Download the Stripe docs listed in llms.txt.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--refresh", action="store_true", help="re-fetch pages already on disk")
    parser.add_argument("--limit", type=int, help="only the first N pages")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args()
    return asyncio.run(
        run(args.out, refresh=args.refresh, limit=args.limit, concurrency=args.concurrency)
    )


if __name__ == "__main__":
    sys.exit(main())
