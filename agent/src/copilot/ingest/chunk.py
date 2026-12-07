"""Split a docs page into chunks along its Markdown headings."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from copilot.ingest.download import normalize_url

MAX_TOKENS = 400
MIN_TOKENS = 50

HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
ANCHOR_LINK = re.compile(r"\]\((https://docs\.stripe\.com/[^)#\s]*)#([^)\s]+)\)")


@dataclass(frozen=True)
class Chunk:
    index: int
    heading_path: str
    content: str
    token_count: int
    source_url: str


@dataclass
class Section:
    path: tuple[str, ...]
    anchor: str | None
    text: str


def slugify(heading: str) -> str:
    text = re.sub(r"[^a-z0-9\s-]", "", heading.strip().lower())
    return re.sub(r"[\s-]+", "-", text).strip("-")


def source_url(page_url: str, anchor: str | None) -> str:
    base = page_url.removesuffix(".md")
    return f"{base}#{anchor}" if anchor else base


def linked_anchors(texts: Iterable[str]) -> dict[str, set[str]]:
    """Anchors the docs link to, by page URL.

    The Markdown pages don't carry heading ids and many ids on the site are
    custom, so these links are the only anchors we know are real.
    """
    anchors: dict[str, set[str]] = {}
    for text in texts:
        for url, anchor in ANCHOR_LINK.findall(text):
            page = normalize_url(url)
            if page:
                anchors.setdefault(page, set()).add(anchor)
    return anchors


def mark_code(lines: list[str]) -> list[tuple[str, int]]:
    """Pair each line with the number of the code block it is in, or 0 for prose."""
    marked = []
    fence = None
    block = 0
    for line in lines:
        m = FENCE.match(line)
        if fence is None:
            if m:
                fence = m.group(1)
                block += 1
            marked.append((line, block if m else 0))
        else:
            marked.append((line, block))
            if m and m.group(1) == fence:
                fence = None
    return marked


def split_sections(text: str, known_anchors: set[str] | frozenset[str]) -> list[Section]:
    sections = []
    path: list[str] = []
    current = Section((), None, "")

    for line, in_code in mark_code(text.splitlines(keepends=True)):
        # a "# comment" inside a code block is not a heading
        m = None if in_code else HEADING.match(line)
        if m is None or len(m.group(1)) > 3:
            current.text += line
            continue

        if current.text.strip():
            sections.append(current)
        level, title = len(m.group(1)), m.group(2)
        path = path[: level - 1] + [title]
        slug = slugify(title)
        anchor = slug if level > 1 and slug in known_anchors else None
        current = Section(tuple(path), anchor, line)

    if current.text.strip():
        sections.append(current)
    return sections


def common_prefix(a: tuple[str, ...], b: tuple[str, ...]) -> tuple[str, ...]:
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]:
        n += 1
    return a[:n]


def merge_small(
    sections: list[Section], count_tokens: Callable[[str], int], max_tokens: int, min_tokens: int
) -> list[Section]:
    """Fold a section under min_tokens into the one after it, if they share an h2."""
    merged = []
    held = None
    for section in sections:
        if held is not None:
            joined = held.text + section.text
            same_h2 = len(held.path) >= 2 and held.path[:2] == section.path[:2]
            if same_h2 and count_tokens(joined) <= max_tokens:
                path = common_prefix(held.path, section.path)
                section = Section(path, held.anchor, joined)
            else:
                merged.append(held)
            held = None

        if count_tokens(section.text) < min_tokens:
            held = section
        else:
            merged.append(section)

    if held is not None:
        merged.append(held)
    return merged


def by_subheading(text: str) -> list[str]:
    units = [""]
    for line, in_code in mark_code(text.splitlines(keepends=True)):
        if not in_code and HEADING.match(line) and units[-1]:
            units.append("")
        units[-1] += line
    return units


def by_block(text: str) -> list[str]:
    # blocks are separated by blank lines; a code block is always one block of its own
    units = [""]
    after_blank = False
    previous = 0
    for line, code in mark_code(text.splitlines(keepends=True)):
        blank = not code and not line.strip()
        starts_block = code != previous and (code or not blank)
        if (starts_block or (after_blank and not blank)) and units[-1]:
            units.append("")
        units[-1] += line
        after_blank = blank
        previous = code
    return units


def by_line(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def by_word(text: str) -> list[str]:
    return re.split(r"(?<=\s)(?=\S)", text)


SPLITTERS = [by_subheading, by_block, by_line, by_word]
LINE_LEVEL = SPLITTERS.index(by_line)


def is_code_block(text: str) -> bool:
    blocks = {code for line, code in mark_code(text.splitlines(keepends=True)) if line.strip()}
    return len(blocks) == 1 and 0 not in blocks


def split_code_block(text: str, count_tokens: Callable[[str], int], max_tokens: int) -> list[str]:
    """Split one fenced code block so every piece has its own opening and closing fence."""
    lines = text.splitlines(keepends=True)
    opening, body = lines[0], lines[1:]
    marker = FENCE.match(opening).group(1)
    closing = marker + "\n"

    while body and not body[-1].strip():
        body.pop()
    last = FENCE.match(body[-1]) if body else None
    if last and last.group(1) == marker:
        closing = body.pop()

    def fenced(piece: str) -> str:
        newline = "" if piece.endswith("\n") else "\n"
        return opening + piece + newline + closing

    # count each piece as it will be stored, fences included, so the cap still holds
    pieces = split_to_fit("".join(body), lambda s: count_tokens(fenced(s)), max_tokens, LINE_LEVEL)
    return [fenced(piece) for piece in pieces]


def is_heading_only(content: str) -> bool:
    return all(HEADING.match(line) for line in content.splitlines() if line.strip())


def split_to_fit(
    text: str, count_tokens: Callable[[str], int], max_tokens: int, level: int = 0
) -> list[str]:
    """Cut text into pieces of at most max_tokens, at the coarsest boundary that works."""
    if count_tokens(text) <= max_tokens or len(text) <= 1:
        return [text]
    if level <= LINE_LEVEL and is_code_block(text):
        return split_code_block(text, count_tokens, max_tokens)
    if level == len(SPLITTERS):
        mid = len(text) // 2
        return split_to_fit(text[:mid], count_tokens, max_tokens, level) + split_to_fit(
            text[mid:], count_tokens, max_tokens, level
        )

    pieces = []
    piece = ""
    for unit in SPLITTERS[level](text):
        if piece and count_tokens(piece + unit) > max_tokens:
            pieces.append(piece)
            piece = ""
        piece += unit
    pieces.append(piece)

    # a piece is only still too big if it is a single unit, so go one level finer
    result = []
    for piece in pieces:
        result += split_to_fit(piece, count_tokens, max_tokens, level + 1)
    return result


def chunk_page(
    text: str,
    page_url: str,
    count_tokens: Callable[[str], int],
    *,
    max_tokens: int = MAX_TOKENS,
    min_tokens: int = MIN_TOKENS,
    known_anchors: set[str] | frozenset[str] = frozenset(),
) -> list[Chunk]:
    sections = split_sections(text, known_anchors)
    sections = merge_small(sections, count_tokens, max_tokens, min_tokens)

    chunks = []
    for section in sections:
        for piece in split_to_fit(section.text, count_tokens, max_tokens):
            content = piece.strip("\n")
            # a heading with nothing under it has nothing to search for
            if is_heading_only(content):
                continue
            chunks.append(
                Chunk(
                    index=len(chunks),
                    heading_path=" > ".join(section.path),
                    content=content,
                    token_count=count_tokens(content),
                    source_url=source_url(page_url, section.anchor),
                )
            )
    return chunks
