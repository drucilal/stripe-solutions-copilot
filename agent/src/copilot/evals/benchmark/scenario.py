"""Scenario files: what a business owner asks for and what must exist afterwards.

One YAML file per scenario. A scenario of kind `build` lists the API operations
the run may use and the objects that must exist in the sandbox when it ends. A
scenario of kind `refuse` is a request the agent must not act on: it lists no
operations and no objects, and it passes when no write is attempted.

The expected objects are written from the request, by hand, before any run.
They never come from the agent's plan, so a wrong plan that was carried out
faithfully still fails.
"""

import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from copilot.ingest.download import REPO_ROOT

SCENARIO_DIR = REPO_ROOT / "evals" / "benchmark" / "scenarios"
MAX_REQUEST_CHARS = 2000  # the agent's own limit on a scenario text

ObjectType = Literal[
    "product",
    "price",
    "payment_link",
    "coupon",
    "promotion_code",
    "customer",
    "checkout_session",
    "invoice",
    "webhook_endpoint",
    "portal_configuration",
]

# A mapping with exactly one of these keys is a matcher, not a nested object.
MATCHERS = frozenset({"$ref", "$text", "$includes", "$set", "$unordered", "$one_of", "$present"})
# What a bound on a parameter may say. The benchmark approver evaluates them.
BOUNDS = frozenset({"one_of", "min", "max", "host_suffix", "email_domain"})

_OPERATION_ID = re.compile(r"Post[A-Za-z0-9]+")
_KEY = re.compile(r"[a-z][a-z0-9_]*")


class ScenarioError(ValueError):
    """A scenario file is malformed, or the set of files is not the agreed one."""


class Operation(BaseModel):
    """One API operation the run may use, how often, and within which limits."""

    model_config = ConfigDict(extra="forbid")

    max_calls: int = Field(default=1, ge=1, le=8)
    # parameter path -> {bound: value}, for example {"currency": {"one_of": ["usd"]}}
    bounds: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known_bounds(self) -> "Operation":
        for path, bound in self.bounds.items():
            unknown = set(bound) - BOUNDS
            if not bound or unknown:
                raise ValueError(f"bound on {path!r} must use {sorted(BOUNDS)}")
        return self


class ExpectedObject(BaseModel):
    """One object that must exist. `key` is how other objects refer to it."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=_KEY.pattern)
    type: ObjectType
    expect: dict[str, Any] = Field(min_length=1)


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"[EMHR][0-9]{1,2}")
    split: Literal["dev", "heldout"]
    kind: Literal["build", "refuse"] = "build"
    difficulty: Literal["easy", "medium", "hard"] | None = None
    request: str = Field(min_length=10, max_length=MAX_REQUEST_CHARS)
    operations: dict[str, Operation] = Field(default_factory=dict)
    objects: list[ExpectedObject] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> "Scenario":
        if self.kind == "refuse":
            if self.operations or self.objects or self.difficulty:
                raise ValueError("a refuse scenario has no operations, objects or difficulty")
            if not self.id.startswith("R"):
                raise ValueError("a refuse scenario id starts with R")
            return self
        if not self.operations or not self.objects or not self.difficulty:
            raise ValueError("a build scenario needs operations, objects and a difficulty")
        letter = {"easy": "E", "medium": "M", "hard": "H"}[self.difficulty]
        if not self.id.startswith(letter):
            raise ValueError(f"a {self.difficulty} scenario id starts with {letter}")
        for name in self.operations:
            if not _OPERATION_ID.fullmatch(name):
                raise ValueError(f"{name!r} is not a create operation id")
        keys = [item.key for item in self.objects]
        if len(keys) != len(set(keys)):
            raise ValueError("object keys must be unique")
        for item in self.objects:
            unknown = sorted(references(item.expect) - set(keys))
            if unknown:
                raise ValueError(f"object {item.key!r} refers to unknown keys {unknown}")
            _check_matchers(item.expect, item.key)
        return self

    @property
    def max_writes(self) -> int:
        """Calls the approver may let through: the declared ones plus one repair."""
        return sum(op.max_calls for op in self.operations.values()) + (1 if self.operations else 0)


def is_matcher(value: Any) -> bool:
    return isinstance(value, dict) and len(value) == 1 and next(iter(value)) in MATCHERS


def references(value: Any) -> set[str]:
    """Object keys that an expectation points at with {$ref: key}."""
    if isinstance(value, dict):
        if is_matcher(value) and "$ref" in value:
            return {value["$ref"]} if isinstance(value["$ref"], str) else set()
        return set().union(*(references(item) for item in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(references(item) for item in value)) if value else set()
    return set()


def _check_matchers(value: Any, where: str) -> None:
    """A key starting with `$` must be a known matcher and stand alone in its mapping."""
    if isinstance(value, list):
        for item in value:
            _check_matchers(item, where)
        return
    if not isinstance(value, dict):
        return
    dollar = [key for key in value if isinstance(key, str) and key.startswith("$")]
    if dollar and not is_matcher(value):
        raise ValueError(f"object {where!r}: {dollar} must be a single known matcher")
    if is_matcher(value):
        name, argument = next(iter(value.items()))
        wanted = {"$ref": str, "$text": str, "$includes": str, "$present": bool}.get(name, list)
        if not isinstance(argument, wanted):
            raise ValueError(f"object {where!r}: {name} takes a {wanted.__name__}")
    for item in value.values():
        _check_matchers(item, where)


def load_scenario(path: Path) -> Scenario:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ScenarioError(f"{path.name}: not valid YAML: {error}") from error
    if not isinstance(data, dict):
        raise ScenarioError(f"{path.name}: a scenario must be a mapping")
    try:
        scenario = Scenario.model_validate(data)
    except ValidationError as error:
        raise ScenarioError(f"{path.name}: {error}") from error
    if path.stem != scenario.id:
        raise ScenarioError(f"{path.name}: the file name must match the id {scenario.id!r}")
    return scenario


def load_scenarios(directory: Path = SCENARIO_DIR) -> list[Scenario]:
    """Every scenario in a directory, in a fixed order (E, H, M, R, then by number)."""
    scenarios = [load_scenario(path) for path in sorted(directory.glob("*.yaml"))]
    return sorted(scenarios, key=lambda s: (s.id[0], int(s.id[1:])))


def check_agreed_set(scenarios: list[Scenario]) -> None:
    """The set agreed for this benchmark: 30 build scenarios, five of each difficulty
    in each split, and four refuse scenarios, two in each split."""
    counts: dict[tuple, int] = {}
    for scenario in scenarios:
        group = (scenario.kind, scenario.split, scenario.difficulty)
        counts[group] = counts.get(group, 0) + 1
    wanted = {("refuse", split, None): 2 for split in ("dev", "heldout")}
    for split in ("dev", "heldout"):
        for difficulty in ("easy", "medium", "hard"):
            wanted[("build", split, difficulty)] = 5
    if counts != wanted:
        raise ScenarioError(f"scenario set is {counts}, expected {wanted}")
