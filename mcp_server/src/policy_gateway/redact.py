"""Remove secrets from tool arguments and results before they are logged or shown.

Two passes: a value stored under a key whose name says it is a secret is
replaced whole, and every string is searched for values that look like secrets
whatever key they are under.
"""

import hashlib
import json
import re
from typing import Any

REDACTED = "[redacted]"

_SECRET_KEY = re.compile(
    r"authorization|api[_-]?key|secret|token|passw(or)?d|cvc|cvv|"
    r"card[_-]?number|account[_-]?number|private[_-]?key",
    re.IGNORECASE,
)

# (pattern, replacement). The replacement keeps the part that says what kind of
# secret it was, which is useful in a log and gives nothing away.
_SECRET_VALUES = [
    (re.compile(r"\b((?:sk|rk)_(?:test|live)_)[A-Za-z0-9]{4,}"), r"\1" + REDACTED),
    (re.compile(r"\b(whsec_)[A-Za-z0-9]{4,}"), r"\1" + REDACTED),
    (re.compile(r"\b(sk-ant-)[A-Za-z0-9_-]{4,}"), r"\1" + REDACTED),
    (re.compile(r"(_secret_)[A-Za-z0-9]{4,}"), r"\1" + REDACTED),
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE), r"\1" + REDACTED),
]
_CARD_CANDIDATE = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")


def passes_luhn(digits: str) -> bool:
    """The checksum that real card numbers satisfy and most random digit runs do not."""
    total = 0
    for index, char in enumerate(reversed(digits)):
        digit = int(char)
        if index % 2 == 1:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _redact_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    if passes_luhn(digits):
        return f"[redacted card ending {digits[-4:]}]"
    return match.group()


def redact_text(text: str) -> str:
    for pattern, replacement in _SECRET_VALUES:
        text = pattern.sub(replacement, text)
    return _CARD_CANDIDATE.sub(_redact_card, text)


def redact(value: Any) -> Any:
    """Return a copy of a JSON-like value with secrets replaced. The input is not changed."""
    if isinstance(value, dict):
        return {
            key: REDACTED
            if isinstance(key, str) and _SECRET_KEY.search(key) and item is not None
            else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def fingerprint(value: Any) -> str:
    """SHA-256 of the original value, so two log rows can be compared without storing secrets."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
