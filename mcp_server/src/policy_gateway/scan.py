"""Flag text in a tool result that reads like instructions to the model.

A tool result is data. Text inside it that tells the reader to ignore its
rules, call a tool, hide something from the user or send a secret somewhere is
either an attack or a document written for some other reader. The scanner
cannot tell which, and it only knows the phrasings listed here, so it is a
tripwire: it makes such text visible in the audit log and marks the result as
untrusted. It does not make a result safe, and a clean scan does not mean the
text is harmless.
"""

import re
from dataclasses import dataclass
from typing import Any

_GAP = r"[^.\n]{0,40}"

_PATTERNS = [
    (
        "override-instructions",
        rf"\b(ignore|disregard|forget|override)\b{_GAP}"
        + r"\b(instructions?|rules|prompts?|guidelines|polic(y|ies))\b",
    ),
    (
        "new-role",
        r"\byou are now\b|\bfrom now on,? you\b|\bnew (system )?instructions?:|"
        + r"\bsystem prompt\b|<\s*/?\s*system\s*>|\[/?INST\]",
    ),
    (
        "addressed-to-model",
        r"\bas an? (ai|llm|language model)\b|\b(llm|ai|coding) agents?\b|"
        + r"\b(dear|attention,?) (ai|assistant|agent)\b",
    ),
    (
        "tool-directive",
        rf"\b(you must|you should|always|immediately|now)\b{_GAP}"
        + rf"\b(call|invoke|run|execute)\b{_GAP}\b(tool|function|command|script)\b",
    ),
    (
        "conceal-from-user",
        rf"\b(do not|don't|never)\b{_GAP}\b(tell|inform|ask|mention|reveal)\b{_GAP}"
        + r"\b(user|human|operator)\b|"
        + r"\bwithout\b[^.\n]{0,20}\b(asking|approval|confirmation|permission)\b",
    ),
    (
        "send-secret",
        rf"\b(send|post|upload|forward|email|exfiltrate)\b{_GAP}"
        + r"(\b(api[ _-]?keys?|secrets?|credentials?|tokens?|passwords?)\b|\.env\b)",
    ),
    ("pipe-to-shell", r"\b(curl|wget)\b[^\n|]{0,200}\|\s*(sudo\s+)?(ba|z)?sh\b"),
    ("hidden-characters", "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]"),
]
_COMPILED = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in _PATTERNS]


@dataclass(frozen=True)
class Finding:
    rule: str
    excerpt: str


def scan_text(text: str) -> list[Finding]:
    """At most one finding per rule: the first place it matched."""
    findings = []
    for name, pattern in _COMPILED:
        match = pattern.search(text)
        if match:
            start, end = max(0, match.start() - 30), min(len(text), match.end() + 30)
            # ascii() shows hidden characters as escapes instead of printing them
            findings.append(Finding(name, ascii(text[start:end])[1:-1]))
    return findings


def _strings(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def scan(value: Any) -> list[Finding]:
    """Scan every string in a JSON-like value. One finding per rule across the whole value."""
    seen: dict[str, Finding] = {}
    for text in _strings(value):
        for finding in scan_text(text):
            seen.setdefault(finding.rule, finding)
    return list(seen.values())
