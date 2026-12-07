"""Parser tests for the docs downloader."""

from pathlib import Path

import pytest

from copilot.ingest.download import DocEntry, normalize_url, parse_llms_txt, relative_path_for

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
