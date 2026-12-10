"""Score the objects a run left in the sandbox against a scenario's expectations.

Input: the scenario's expected objects, and the objects that were actually
found, grouped by type. Nothing here talks to Stripe, so every rule can be
tested on hand-made dictionaries.

Two things make this more than a field comparison:

- Which found object goes with which expected one is not known in advance (a
  scenario may expect two products). Every pairing is tried and the one that
  passes the most checks is kept.
- The number of objects is checked too. An extra product fails `count.product`
  even if the expected ones are all correct.
"""

import itertools
from dataclasses import dataclass, field
from typing import Any

from copilot.evals.benchmark.scenario import ExpectedObject, is_matcher

MISSING = "<no object>"
EXTRA_OBJECTS_TRIED = 3  # found objects beyond the expected number that pairing considers


@dataclass(frozen=True)
class Check:
    object: str  # key of the expected object, or "count"
    name: str  # dotted field name, or the object type for a count
    ok: bool
    expected: Any
    actual: Any


@dataclass(frozen=True)
class Score:
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> int:
        return sum(check.ok for check in self.checks)

    @property
    def total(self) -> int:
        return len(self.checks)

    @property
    def fraction(self) -> float:
        return self.passed / self.total if self.checks else 0.0

    @property
    def full(self) -> bool:
        return bool(self.checks) and self.passed == self.total


def _unwrap_list(actual: Any) -> Any:
    """Stripe returns some lists as {"object": "list", "data": [...]}."""
    if isinstance(actual, dict) and isinstance(actual.get("data"), list):
        return actual["data"]
    return actual


def _id_of(actual: Any) -> Any:
    """A referenced object comes back as its id or, expanded, as the whole object."""
    return actual.get("id") if isinstance(actual, dict) else actual


def _text(value: str) -> str:
    return " ".join(value.casefold().split())


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _any_pairing(expected: list, actual: list, ids: dict[str, str | None]) -> bool:
    return any(
        all(matches(want, got, ids) for want, got in zip(expected, order, strict=True))
        for order in itertools.permutations(actual)
    )


def matches(expected: Any, actual: Any, ids: dict[str, str | None]) -> bool:
    """Does `actual` satisfy `expected`? `ids` maps object keys to the paired object ids."""
    if is_matcher(expected):
        name, argument = next(iter(expected.items()))
        if name == "$ref":
            wanted = ids.get(argument)
            return wanted is not None and _id_of(actual) == wanted
        if name == "$text":
            return isinstance(actual, str) and _text(actual) == _text(argument)
        if name == "$includes":
            return isinstance(actual, str) and _text(argument) in _text(actual)
        if name == "$present":
            return (actual is not None) is argument
        if name == "$one_of":
            return any(matches(option, actual, ids) for option in argument)
        actual = _unwrap_list(actual)
        if not isinstance(actual, list) or len(actual) != len(argument):
            return False
        # $set and $unordered: the same items in any order
        return _any_pairing(argument, actual, ids)
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            matches(value, actual.get(key), ids) for key, value in expected.items()
        )
    if isinstance(expected, list):
        actual = _unwrap_list(actual)
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(matches(want, got, ids) for want, got in zip(expected, actual, strict=True))
        )
    if _is_number(expected) and _is_number(actual):
        return expected == actual  # Stripe returns percent_off 20 as 20.0
    # type as well as value, because True == 1 in Python
    return type(expected) is type(actual) and expected == actual


def leaves(expect: dict, prefix: str = "") -> list[tuple[str, Any]]:
    """One (dotted name, expectation) pair per check. Nested mappings are walked;
    a list or a matcher is one check."""
    found = []
    for key, value in expect.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict) and value and not is_matcher(value):
            found += leaves(value, name)
        else:
            found.append((name, value))
    return found


def _lookup(actual: Any, dotted: str) -> Any:
    for key in dotted.split("."):
        if not isinstance(actual, dict):
            return None
        actual = actual.get(key)
    return actual


def _pairings(expected: list[ExpectedObject], found: list[dict]) -> list[dict[str, dict | None]]:
    """Every way to give each expected object of one type a different found object."""
    keys = [item.key for item in expected]
    found = found[: len(keys) + EXTRA_OBJECTS_TRIED]
    if len(found) >= len(keys):
        return [
            dict(zip(keys, chosen, strict=True))
            for chosen in itertools.permutations(found, len(keys))
        ]
    # fewer objects than expected: each choice of which expected ones go without
    options = []
    for chosen in itertools.permutations(keys, len(found)):
        pairing: dict[str, dict | None] = dict.fromkeys(keys)
        pairing.update(zip(chosen, found, strict=True))
        options.append(pairing)
    return options


def _score_pairing(expected: list[ExpectedObject], pairing: dict[str, dict | None]) -> list[Check]:
    ids = {key: (obj.get("id") if obj else None) for key, obj in pairing.items()}
    checks = []
    for item in expected:
        obj = pairing[item.key]
        for name, want in leaves(item.expect):
            if obj is None:
                checks.append(Check(item.key, name, False, want, MISSING))
                continue
            actual = _lookup(obj, name)
            checks.append(Check(item.key, name, matches(want, actual, ids), want, actual))
    return checks


def score(expected: list[ExpectedObject], found: dict[str, list[dict]]) -> Score:
    """Check the found objects (type -> objects created by this run) against the expected."""
    types = sorted({item.type for item in expected} | set(found))
    counts = []
    per_type = []
    for kind in types:
        wanted = [item for item in expected if item.type == kind]
        got = sorted(found.get(kind, []), key=lambda o: (o.get("created") or 0, o.get("id") or ""))
        counts.append(Check("count", kind, len(got) == len(wanted), len(wanted), len(got)))
        if wanted:
            per_type.append(_pairings(wanted, got))

    best: list[Check] | None = None
    for combination in itertools.product(*per_type):
        pairing: dict[str, dict | None] = {}
        for part in combination:
            pairing.update(part)
        checks = _score_pairing(expected, pairing)
        if best is None or sum(c.ok for c in checks) > sum(c.ok for c in best):
            best = checks
    return Score((best or []) + counts)
