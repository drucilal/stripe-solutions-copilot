"""Load a policy file and decide what happens to one tool call.

A policy is a list of rules. Each rule names a tool, says whether the calls it
covers read or write, and gives an action: allow, approve (a person must say
yes first) or deny. A rule can be narrowed in two ways:

- `when`: conditions on argument values, for tools that take an operation name
  or an object id as an argument.
- `http`: for tools that take an HTTP method and a path as arguments. The pair
  is normalized first (see normalize.py) and compared with `methods` and `paths`.

Three properties are enforced in code and cannot be changed from the file:

1. A call that no rule matches is denied, and so is a tool with no rules.
2. When several rules match, the strictest action wins (deny, then approve,
   then allow), whatever their order in the file.
3. A rule cannot allow a write. Loading such a file fails.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from policy_gateway.normalize import (
    METHODS,
    NormalizedRequest,
    PathPattern,
    RequestRejected,
    id_pattern,
    normalize_request,
)

ALLOW, APPROVE, DENY = "allow", "approve", "deny"
READ, WRITE = "read", "write"
_STRICTNESS = {ALLOW: 0, APPROVE: 1, DENY: 2}
_SAFE_METHODS = frozenset({"GET", "HEAD"})
_RULE_KEYS = {"name", "tool", "kind", "action", "when", "http", "methods", "paths"}
_MISSING = object()


class PolicyError(ValueError):
    """The policy file is malformed or breaks one of the built-in properties."""


@dataclass(frozen=True)
class OneOf:
    """The argument must equal one of the listed values, with the same type."""

    values: tuple[Any, ...]

    def holds(self, value: Any) -> bool:
        # type() as well as ==, because True == 1 and 1 == 1.0 in Python
        return any(type(value) is type(v) and value == v for v in self.values)


@dataclass(frozen=True)
class IsId:
    """The argument must be a single identifier, optionally with a fixed prefix."""

    pattern: re.Pattern[str]

    def holds(self, value: Any) -> bool:
        return isinstance(value, str) and self.pattern.fullmatch(value) is not None


@dataclass(frozen=True)
class HttpMatch:
    method_arg: str
    path_arg: str
    methods: frozenset[str]
    paths: tuple[PathPattern, ...]


@dataclass(frozen=True)
class Rule:
    name: str
    tool: str
    kind: str
    action: str
    when: tuple[tuple[str, OneOf | IsId], ...] = ()
    http: HttpMatch | None = None


@dataclass(frozen=True)
class Decision:
    action: str
    reason: str
    kind: str | None = None
    rule: str | None = None
    request: NormalizedRequest | None = None
    # for http rules: the method and path arguments in their canonical form
    canonical: tuple[tuple[str, str], ...] = ()


def lookup(arguments: Any, dotted: str) -> Any:
    """Follow "a.b.c" through nested dicts. Returns _MISSING when a step is absent."""
    current = arguments
    for key in dotted.split("."):
        if not isinstance(current, dict) or key not in current:
            return _MISSING
        current = current[key]
    return current


class Policy:
    def __init__(self, rules: list[Rule]) -> None:
        self.rules = tuple(rules)
        self._by_tool: dict[str, list[Rule]] = {}
        for rule in rules:
            self._by_tool.setdefault(rule.tool, []).append(rule)

    def is_visible(self, tool: str) -> bool:
        """A tool is listed to the client only if some rule could let a call through."""
        return any(rule.action != DENY for rule in self._by_tool.get(tool, []))

    def decide(self, tool: str, arguments: Any) -> Decision:
        rules = self._by_tool.get(tool)
        if not rules:
            return Decision(DENY, f"no rule for tool {tool!r}")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return Decision(DENY, "arguments must be an object")

        request = None
        kind = None
        http_rule = next((rule.http for rule in rules if rule.http), None)
        if http_rule is not None:
            try:
                request = normalize_request(
                    arguments.get(http_rule.method_arg), arguments.get(http_rule.path_arg)
                )
            except RequestRejected as error:
                return Decision(DENY, f"request rejected: {error}")
            kind = READ if request.method in _SAFE_METHODS else WRITE
            path = request.path + (f"?{request.query}" if request.query else "")
            canonical = ((http_rule.method_arg, request.method), (http_rule.path_arg, path))
        else:
            canonical = ()

        matched = [rule for rule in rules if _matches(rule, arguments, request)]
        if not matched:
            return Decision(DENY, "no rule matches this call", kind=kind, request=request)

        # max() keeps the first of several equally strict rules
        winner = max(matched, key=lambda rule: _STRICTNESS[rule.action])
        if any(rule.kind == WRITE for rule in matched):
            kind = WRITE
        return Decision(
            winner.action,
            f"rule {winner.name!r}",
            kind=kind or winner.kind,
            rule=winner.name,
            request=request,
            canonical=canonical,
        )


def _matches(rule: Rule, arguments: dict, request: NormalizedRequest | None) -> bool:
    if rule.http is not None:
        if request is None or request.method not in rule.http.methods:
            return False
        if not any(pattern.matches(request.path) for pattern in rule.http.paths):
            return False
    for dotted, condition in rule.when:
        value = lookup(arguments, dotted)
        if value is _MISSING or not condition.holds(value):
            return False
    return True


def load_policy(source: str | Path) -> Policy:
    """Parse and validate a policy. Accepts YAML text or the path of a YAML file."""
    text = source.read_text(encoding="utf-8") if isinstance(source, Path) else source
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise PolicyError(f"policy is not valid YAML: {error}") from error
    if not isinstance(data, dict):
        raise PolicyError("policy must be a mapping with 'version', 'default' and 'rules'")
    unknown = set(data) - {"version", "default", "rules"}
    if unknown:
        raise PolicyError(f"unknown top-level keys: {sorted(unknown)}")
    if data.get("version") != 1:
        raise PolicyError("policy 'version' must be 1")
    # The default is not configurable. It has to be written out so that nobody
    # reading the file has to know that.
    if data.get("default") != DENY:
        raise PolicyError("policy 'default' must be 'deny'")
    raw_rules = data.get("rules")
    if not isinstance(raw_rules, list):
        raise PolicyError("policy 'rules' must be a list")

    rules = [_parse_rule(raw, index) for index, raw in enumerate(raw_rules)]
    names = [rule.name for rule in rules]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise PolicyError(f"duplicate rule names: {duplicates}")
    _check_http_arguments_agree(rules)
    return Policy(rules)


def _parse_rule(raw: Any, index: int) -> Rule:
    if not isinstance(raw, dict):
        raise PolicyError(f"rule {index} must be a mapping")
    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise PolicyError(f"rule {index} needs a 'name'")
    where = f"rule {name!r}"
    unknown = set(raw) - _RULE_KEYS
    if unknown:
        raise PolicyError(f"{where}: unknown keys {sorted(unknown)}")
    tool = raw.get("tool")
    if not isinstance(tool, str) or not tool:
        raise PolicyError(f"{where}: 'tool' must be a tool name")
    kind = raw.get("kind")
    if kind not in (READ, WRITE):
        raise PolicyError(f"{where}: 'kind' must be 'read' or 'write'")
    action = raw.get("action")
    if action not in _STRICTNESS:
        raise PolicyError(f"{where}: 'action' must be 'allow', 'approve' or 'deny'")
    if kind == WRITE and action == ALLOW:
        raise PolicyError(f"{where}: a write cannot be allowed without approval")

    http = _parse_http(raw, where)
    if http is not None and kind == READ and not http.methods <= _SAFE_METHODS:
        raise PolicyError(f"{where}: a 'read' rule may only list GET and HEAD")
    return Rule(name, tool, kind, action, _parse_when(raw.get("when"), where), http)


def _parse_http(raw: dict, where: str) -> HttpMatch | None:
    http = raw.get("http")
    if http is None:
        if "methods" in raw or "paths" in raw:
            raise PolicyError(f"{where}: 'methods' and 'paths' need an 'http' entry")
        return None
    if not isinstance(http, dict) or set(http) != {"method", "path"}:
        raise PolicyError(f"{where}: 'http' must name the 'method' and 'path' arguments")
    if not all(isinstance(value, str) and value for value in http.values()):
        raise PolicyError(f"{where}: 'http' argument names must be strings")
    methods = raw.get("methods")
    if not isinstance(methods, list) or not methods:
        raise PolicyError(f"{where}: 'methods' must be a non-empty list")
    if not all(isinstance(method, str) and method in METHODS for method in methods):
        raise PolicyError(f"{where}: 'methods' must be upper-case HTTP methods")
    paths = raw.get("paths")
    if not isinstance(paths, list) or not paths:
        raise PolicyError(f"{where}: 'paths' must be a non-empty list")
    try:
        patterns = tuple(PathPattern.parse(path) for path in paths)
    except ValueError as error:
        raise PolicyError(f"{where}: {error}") from error
    return HttpMatch(http["method"], http["path"], frozenset(methods), patterns)


def _parse_when(raw: Any, where: str) -> tuple[tuple[str, OneOf | IsId], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not raw:
        raise PolicyError(f"{where}: 'when' must be a non-empty mapping")
    conditions = []
    for dotted, expected in raw.items():
        if not isinstance(dotted, str) or not dotted or "" in dotted.split("."):
            raise PolicyError(f"{where}: invalid argument name {dotted!r} in 'when'")
        conditions.append((dotted, _parse_condition(expected, where, dotted)))
    return tuple(conditions)


def _parse_condition(expected: Any, where: str, dotted: str) -> OneOf | IsId:
    if isinstance(expected, str) and expected.startswith("{"):
        pattern = id_pattern(expected)
        if pattern is None:
            raise PolicyError(f"{where}: {expected!r} is not '{{id}}' or '{{id:prefix}}'")
        return IsId(pattern)
    values = expected if isinstance(expected, list) else [expected]
    if not values or not all(isinstance(v, str | int | float | bool) for v in values):
        raise PolicyError(f"{where}: condition on {dotted!r} must be a value or a list of values")
    return OneOf(tuple(values))


def _check_http_arguments_agree(rules: list[Rule]) -> None:
    """All http rules for one tool must read the method and path from the same arguments."""
    seen: dict[str, tuple[str, str]] = {}
    for rule in rules:
        if rule.http is None:
            continue
        names = (rule.http.method_arg, rule.http.path_arg)
        if seen.setdefault(rule.tool, names) != names:
            raise PolicyError(f"rules for tool {rule.tool!r} disagree on the 'http' argument names")
