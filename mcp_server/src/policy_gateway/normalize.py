"""Put the method and path of a generic API call into one canonical form.

Some upstream tools take an HTTP method and a path as arguments, so one tool
name covers both harmless and dangerous calls. Policy rules match on the method
and path, which only works if every spelling of a path is reduced to the same
string first. Otherwise "/v1/products/../refunds" or "/v1/%72efunds" could match
a rule written for products, or miss a rule written for refunds.

Two rules decide what happens to an input:

- A spelling with exactly one meaning is normalized: letter case of the method,
  repeated and trailing slashes, percent-encoded ordinary characters, "." and
  ".." segments, and a query string (split off, never matched).
- A spelling that servers are known to read differently is rejected: an encoded
  slash, double encoding, a backslash, control or non-ASCII characters, a
  fragment, a full URL, and ".." that climbs above the root.

A rejected request is never forwarded. The caller treats it as a denial.
"""

import re
from dataclasses import dataclass
from urllib.parse import unquote

METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})

# What one path segment may contain once it has been percent-decoded a single
# time. "%" is not in the set, so anything still encoded after one pass (double
# encoding, or a malformed escape) is rejected. Neither are "/" and "\", so an
# encoded separator cannot hide inside a segment.
_SEGMENT = re.compile(r"[A-Za-z0-9_.~-]+")
_ID = re.compile(r"[A-Za-z0-9_]+")
_PLACEHOLDER = re.compile(r"\{id(?::([A-Za-z0-9_]+))?\}")


class RequestRejected(ValueError):
    """The method or path cannot be given one unambiguous meaning."""


@dataclass(frozen=True)
class NormalizedRequest:
    method: str
    path: str
    query: str


def normalize_method(method: object) -> str:
    # isascii() first: some non-ASCII letters upper-case into ASCII ones
    # ("poſt".upper() == "POST"), and that string is not what upstream would see.
    if not isinstance(method, str) or not method.isascii():
        raise RequestRejected("method must be an ASCII string")
    upper = method.upper()
    if upper not in METHODS:
        raise RequestRejected(f"unknown method {method!r}")
    return upper


def normalize_path(raw: object) -> tuple[str, str]:
    """Return the canonical path and the query string that followed it."""
    if not isinstance(raw, str):
        raise RequestRejected("path must be a string")
    if "#" in raw:
        raise RequestRejected("path must not contain a fragment")
    path, _, query = raw.partition("?")
    if not path.startswith("/"):
        raise RequestRejected("path must start with '/' and must not be a full URL")
    if path.startswith("//"):
        raise RequestRejected("path must not start with '//' (it can name another host)")

    segments: list[str] = []
    # Split on the literal slashes first and decode each piece on its own, so a
    # slash that was encoded shows up inside a segment and is rejected there.
    for piece in path.split("/"):
        if piece == "":
            continue  # repeated or trailing slash
        segment = unquote(piece)
        if not _SEGMENT.fullmatch(segment):
            raise RequestRejected(f"path segment {piece!r} has characters that are not allowed")
        if segment == ".":
            continue
        if segment == "..":
            if not segments:
                raise RequestRejected("path climbs above the root")
            segments.pop()
            continue
        segments.append(segment)
    return "/" + "/".join(segments), query


def normalize_request(method: object, path: object) -> NormalizedRequest:
    canonical_path, query = normalize_path(path)
    return NormalizedRequest(normalize_method(method), canonical_path, query)


def id_pattern(text: str) -> re.Pattern[str] | None:
    """Compile "{id}" or "{id:prefix}" into a pattern for one identifier.

    Returns None when the text is not a placeholder.
    """
    placeholder = _PLACEHOLDER.fullmatch(text)
    if placeholder is None:
        return None
    return re.compile(re.escape(placeholder.group(1) or "") + _ID.pattern)


@dataclass(frozen=True)
class PathPattern:
    """A path a policy rule applies to, compared one segment at a time.

    A segment is literal text, "{id}" for any single identifier, or
    "{id:prefix}" for an identifier that starts with the prefix, as in
    "/v1/products/{id:prod_}". A placeholder never spans a slash and there is no
    wildcard for "the rest of the path", so a rule covers exactly the depth it
    was written for.
    """

    text: str
    segments: tuple[str | re.Pattern[str], ...]

    @classmethod
    def parse(cls, text: str) -> "PathPattern":
        if not isinstance(text, str) or not text.startswith("/"):
            raise ValueError(f"path pattern {text!r} must start with '/'")
        parts = text.split("/")[1:]
        if text != "/" and "" in parts:
            raise ValueError(f"path pattern {text!r} has an empty segment or a trailing slash")
        segments: list[str | re.Pattern[str]] = []
        for part in parts if text != "/" else []:
            identifier = id_pattern(part)
            if identifier:
                segments.append(identifier)
            elif _SEGMENT.fullmatch(part) and part not in (".", ".."):
                segments.append(part)
            else:
                raise ValueError(f"path pattern {text!r} has an invalid segment {part!r}")
        return cls(text, tuple(segments))

    def matches(self, path: str) -> bool:
        """Compare against a path that normalize_path has already returned."""
        parts = [] if path == "/" else path.split("/")[1:]
        if len(parts) != len(self.segments):
            return False
        for expected, actual in zip(self.segments, parts, strict=True):
            if isinstance(expected, str):
                if expected != actual:
                    return False
            elif not expected.fullmatch(actual):
                return False
        return True
