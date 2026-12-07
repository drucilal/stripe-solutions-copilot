"""Chunker tests. Token counts here are just word counts."""

import pytest

from copilot.ingest.chunk import chunk_page, linked_anchors, slugify, source_url, split_to_fit

URL = "https://docs.stripe.com/guide.md"


def words(text: str) -> int:
    return len(text.split())


def chunk(text, max_tokens=50, min_tokens=0, known_anchors=frozenset()):
    return chunk_page(
        text,
        URL,
        words,
        max_tokens=max_tokens,
        min_tokens=min_tokens,
        known_anchors=known_anchors,
    )


PAGE = """\
# Guide

Intro text.

## Setup

Install the thing.

### Keys

Use a test key.

#### Rotating keys

Rotate them often.

## Usage

Call the API.
"""


def test_splits_at_h1_h2_h3():
    chunks = chunk(PAGE)
    assert [c.heading_path for c in chunks] == [
        "Guide",
        "Guide > Setup",
        "Guide > Setup > Keys",
        "Guide > Usage",
    ]
    assert [c.index for c in chunks] == [0, 1, 2, 3]


def test_h4_stays_inside_its_section():
    keys = chunk(PAGE)[2]
    assert keys.content.startswith("### Keys")
    assert "#### Rotating keys" in keys.content
    assert "Rotate them often." in keys.content


def test_content_keeps_the_heading_line_and_counts_tokens():
    setup = chunk(PAGE)[1]
    assert setup.content == "## Setup\n\nInstall the thing."
    assert setup.token_count == 5


def test_hash_inside_code_block_is_not_a_heading():
    text = "# Page\n\n## Example\n\n```bash\n# not a heading\n## also not\ncurl x\n```\n\nAfter.\n"
    chunks = chunk(text)
    assert [c.heading_path for c in chunks] == ["Page > Example"]
    assert "# not a heading" in chunks[0].content
    assert "After." in chunks[0].content


def test_text_before_the_first_heading_is_kept():
    chunks = chunk("Loose intro.\n\n## First\n\nBody.\n")
    assert chunks[0].heading_path == ""
    assert chunks[0].content == "Loose intro."
    assert chunks[1].heading_path == "First"


def test_empty_page():
    assert chunk("") == []
    assert chunk("\n\n  \n") == []


def body_words(text):
    """Every word outside heading lines, which may be dropped when nothing follows them."""
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    return " ".join(lines).split()


def para(n, word="word"):
    return " ".join([word] * n)


def test_no_chunk_exceeds_the_cap():
    text = f"# Big\n\n{para(30)}\n\n{para(30)}\n\n{para(30)}\n\n{para(200)}\n"
    chunks = chunk(text, max_tokens=40)
    assert len(chunks) > 4
    assert all(c.token_count <= 40 for c in chunks)
    assert all(c.heading_path == "Big" for c in chunks)


def test_oversized_section_splits_at_h4_first():
    text = f"## Topic\n\n{para(20)}\n\n#### Part one\n\n{para(20)}\n\n#### Part two\n\n{para(20)}\n"
    chunks = chunk(text, max_tokens=30)
    assert len(chunks) == 3
    assert chunks[1].content.startswith("#### Part one")
    assert chunks[2].content.startswith("#### Part two")


def test_oversized_section_splits_between_paragraphs():
    text = f"## Topic\n\n{para(25, 'one')}\n\n{para(25, 'two')}\n"
    chunks = chunk(text, max_tokens=30)
    assert len(chunks) == 2
    assert "two" not in chunks[0].content
    assert "one" not in chunks[1].content


def test_code_block_stays_whole_when_it_fits():
    code = "```python\na = 1\n\nb = 2\n\nc = 3\n```"
    text = f"## Topic\n\n{para(25)}\n\n{code}\n\n{para(25)}\n"
    chunks = chunk(text, max_tokens=30)
    assert sum(code in c.content for c in chunks) == 1


def test_table_stays_whole_when_it_fits():
    table = "| a | b |\n| - | - |\n| 1 | 2 |\n| 3 | 4 |"
    text = f"## Topic\n\n{para(25)}\n\n{table}\n\n{para(25)}\n"
    chunks = chunk(text, max_tokens=30)
    assert sum(table in c.content for c in chunks) == 1


def test_block_bigger_than_the_cap_is_split_by_lines():
    rows = "\n".join(f"| row {i} | value |" for i in range(20))
    chunks = chunk(f"## Table\n\n{rows}\n", max_tokens=30)
    assert len(chunks) > 1
    assert all(c.token_count <= 30 for c in chunks)
    assert all(line.startswith(("|", "#")) for c in chunks for line in c.content.splitlines())


def test_split_to_fit_falls_back_to_characters():
    pieces = split_to_fit("x" * 64, len, 10)
    assert all(len(p) <= 10 for p in pieces)
    assert "".join(pieces) == "x" * 64


def test_no_text_is_lost():
    text = PAGE + f"\n## Long\n\n{para(120)}\n\n```\n# code\n```\n\n| a |\n| - |\n"
    chunks = chunk(text, max_tokens=25)
    assert body_words("\n".join(c.content for c in chunks)) == body_words(text)


SMALL = """\
# Guide

## Setup

Short intro.

### Install

Run the installer and wait for it to finish.

### Verify

Ok.

## Usage

Tiny.

### Calls

Call the API with your key.
"""


def test_small_section_merges_into_the_next_one_under_the_same_h2():
    chunks = chunk(SMALL, max_tokens=50, min_tokens=5)
    setup = chunks[0]
    assert setup.heading_path == "Guide > Setup"
    assert "Short intro." in setup.content
    assert "### Install" in setup.content


def test_small_section_does_not_merge_across_h2():
    chunks = chunk(SMALL, max_tokens=50, min_tokens=5)
    verify = next(c for c in chunks if "### Verify" in c.content)
    assert "## Usage" not in verify.content
    assert verify.heading_path == "Guide > Setup > Verify"


def test_small_section_does_not_merge_past_the_cap():
    chunks = chunk(SMALL, max_tokens=10, min_tokens=5)
    setup = next(c for c in chunks if c.content.startswith("## Setup"))
    assert "### Install" not in setup.content


def test_merged_siblings_are_labelled_with_their_parent():
    text = "# G\n\n## Topic\n\nEnough words here to stand alone.\n\n### A\n\nTiny.\n\n### B\n\nMore words.\n"
    chunks = chunk(text, max_tokens=50, min_tokens=5)
    merged = next(c for c in chunks if "### A" in c.content)
    assert "### B" in merged.content
    assert merged.heading_path == "G > Topic"


def test_page_title_is_not_merged_into_the_first_section():
    chunks = chunk("# Guide\n\nShort.\n\n## Setup\n\nInstall the thing now.\n", min_tokens=5)
    assert [c.content for c in chunks] == [
        "# Guide\n\nShort.",
        "## Setup\n\nInstall the thing now.",
    ]


def test_heading_with_nothing_under_it_is_dropped():
    chunks = chunk("# Guide\n\n## Empty\n\n## Setup\n\nInstall it.\n\n### Also empty\n")
    assert [c.content for c in chunks] == ["## Setup\n\nInstall it."]
    assert [c.index for c in chunks] == [0]


def test_split_code_block_gets_fences_on_every_piece():
    code = "\n".join(f"line_{i} = {i}" for i in range(30))
    text = f"## Example\n\nIntro.\n\n```python\n{code}\n```\n\nAfter.\n"
    chunks = chunk(text, max_tokens=30)

    pieces = [c for c in chunks if "line_" in c.content]
    assert len(pieces) > 1
    for piece in pieces:
        assert piece.content.startswith("```python\n")
        assert piece.content.endswith("\n```")
        assert piece.content.count("```") == 2
        assert piece.token_count <= 30
    kept = [line for p in pieces for line in p.content.splitlines() if line.startswith("line_")]
    assert kept == code.splitlines()


def test_code_block_without_a_closing_fence_is_still_closed():
    code = "\n".join(f"line_{i} = {i}" for i in range(30))
    chunks = chunk(f"## Example\n\n```\n{code}\n", max_tokens=30)
    assert all(c.content.count("```") == 2 for c in chunks)
    assert all(c.token_count <= 30 for c in chunks)


def test_hash_comments_in_a_split_code_block_are_kept():
    code = "\n".join(f"# comment number {i}" for i in range(30))
    chunks = chunk(f"## Example\n\n```bash\n{code}\n```\n", max_tokens=30)
    assert sum(c.content.count("# comment") for c in chunks) == 30


def test_source_url_without_known_anchor_is_the_page():
    assert all(c.source_url == "https://docs.stripe.com/guide" for c in chunk(PAGE))


def test_source_url_uses_anchor_only_when_known():
    chunks = chunk(PAGE, known_anchors={"keys", "guide", "something-else"})
    urls = {c.heading_path: c.source_url for c in chunks}
    assert urls["Guide > Setup > Keys"] == "https://docs.stripe.com/guide#keys"
    assert urls["Guide > Setup"] == "https://docs.stripe.com/guide"
    # the page title links to the page, even if its slug happens to be an anchor
    assert urls["Guide"] == "https://docs.stripe.com/guide"


def test_pieces_of_a_split_section_share_its_anchor():
    text = f"## Topic\n\n{para(25)}\n\n{para(25)}\n"
    chunks = chunk(text, max_tokens=30, known_anchors={"topic"})
    assert [c.source_url for c in chunks] == ["https://docs.stripe.com/guide#topic"] * 2


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Test card numbers", "test-card-numbers"),
        ("(Optional) Set up simulations", "optional-set-up-simulations"),
        ("Use `stripe listen`", "use-stripe-listen"),
        ("  Spaces   and -- dashes  ", "spaces-and-dashes"),
        ("3D Secure 2", "3d-secure-2"),
    ],
)
def test_slugify(heading, slug):
    assert slugify(heading) == slug


def test_source_url():
    assert source_url("https://docs.stripe.com/a/b.md", None) == "https://docs.stripe.com/a/b"
    assert source_url("https://docs.stripe.com/a/b.md", "x") == "https://docs.stripe.com/a/b#x"


def test_linked_anchors_groups_by_page():
    first = (
        "See [schedule](https://docs.stripe.com/payouts.md#payout-schedule) and "
        "[timing](https://docs.stripe.com/payouts#timing)."
    )
    second = (
        "Also [zero](https://docs.stripe.com/currencies.md#zero-decimal), "
        "[no anchor](https://docs.stripe.com/refunds.md), "
        "[elsewhere](https://example.com/page#frag)."
    )
    assert linked_anchors([first, second]) == {
        "https://docs.stripe.com/payouts.md": {"payout-schedule", "timing"},
        "https://docs.stripe.com/currencies.md": {"zero-decimal"},
    }
