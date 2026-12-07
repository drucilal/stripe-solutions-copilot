"""Parse the list of Stripe docs pages in llms.txt."""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DOCS_HOST = "docs.stripe.com"

LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
LIST_ENTRY = re.compile(r"^\s*[-*]\s+\[([^\]]+)\]\((https?://[^)\s]+)\)(?::\s*(.*))?$")
HEADING = re.compile(r"^(#{2,3})\s+(.*?)\s*$")


@dataclass(frozen=True)
class DocEntry:
    url: str
    title: str
    description: str
    section: str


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
