"""Automatic approver for sandbox benchmarks, bounded to one scenario at a time.

A benchmark run cannot wait for a person at a terminal, and it must never open
an unrestricted write path. This approver reads a scenario's declared
operations, call limits and parameter bounds:

- A refuse scenario allows no writes.
- A build scenario allows only its declared operations, up to each operation's
  `max_calls` plus at most one shared repair call across the whole run.
- Every declared parameter bound (`one_of`, `min`, `max`, `host_suffix`,
  `email_domain`) must hold on any matching parameter sent in the call.
- Anything outside those limits is denied with an `out_of_scope:` detail,
  which the gateway records in the audit log.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import anyio
import yaml

from policy_gateway.approval import ApprovalOutcome, ApprovalRequest

BOUNDS = frozenset({"one_of", "min", "max", "host_suffix", "email_domain"})
_SCENARIO_IN_RUN_ID = re.compile(r"^run_(?:bench_)?([A-Z][0-9]{1,2})_")
_MISSING = object()


class ScopeError(ValueError):
    """A benchmark scope file is malformed."""


@dataclass(frozen=True)
class OperationScope:
    max_calls: int = 1
    bounds: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class ScenarioScope:
    id: str
    kind: str = "build"
    operations: dict[str, OperationScope] = field(default_factory=dict)

    @property
    def max_writes(self) -> int:
        return sum(op.max_calls for op in self.operations.values()) + (
            1 if self.operations else 0
        )


def is_sandbox_key(token: str | None) -> bool:
    """True only for Stripe test-mode keys (never live keys or empty tokens)."""
    return isinstance(token, str) and token.startswith(("sk_test_", "rk_test_"))


def load_scope(path: Path) -> ScenarioScope:
    """Load the approval scope section of one scenario YAML file."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ScopeError(f"{path.name}: not valid YAML: {error}") from error
    if not isinstance(data, dict):
        raise ScopeError(f"{path.name}: scope must be a mapping")
    scenario_id = data.get("id")
    if not isinstance(scenario_id, str) or not re.fullmatch(r"[EMHR][0-9]{1,2}", scenario_id):
        raise ScopeError(f"{path.name}: invalid scenario id {scenario_id!r}")
    kind = data.get("kind", "build")
    if kind not in ("build", "refuse"):
        raise ScopeError(f"{path.name}: kind must be 'build' or 'refuse'")

    raw_ops = data.get("operations") or {}
    if not isinstance(raw_ops, dict):
        raise ScopeError(f"{path.name}: operations must be a mapping")
    if kind == "refuse" and raw_ops:
        raise ScopeError(f"{path.name}: refuse scenario cannot declare operations")
    if kind == "build" and not raw_ops:
        raise ScopeError(f"{path.name}: build scenario must declare operations")

    operations: dict[str, OperationScope] = {}
    for op_id, raw_spec in raw_ops.items():
        if not isinstance(op_id, str) or not op_id:
            raise ScopeError(f"{path.name}: invalid operation id {op_id!r}")
        if raw_spec is None:
            raw_spec = {}
        if not isinstance(raw_spec, dict):
            raise ScopeError(f"{path.name}: operation {op_id!r} must be a mapping")
        max_calls = raw_spec.get("max_calls", 1)
        if isinstance(max_calls, bool) or not isinstance(max_calls, int) or max_calls < 1:
            raise ScopeError(f"{path.name}: {op_id}.max_calls must be a positive integer")
        raw_bounds = raw_spec.get("bounds") or {}
        if not isinstance(raw_bounds, dict):
            raise ScopeError(f"{path.name}: {op_id}.bounds must be a mapping")
        bounds: dict[str, dict[str, Any]] = {}
        for param_path, rule in raw_bounds.items():
            if not isinstance(param_path, str) or not param_path:
                raise ScopeError(f"{path.name}: invalid bound path {param_path!r}")
            if not isinstance(rule, dict) or not rule or (set(rule) - BOUNDS):
                raise ScopeError(
                    f"{path.name}: bound on {param_path!r} must use {sorted(BOUNDS)}"
                )
            bounds[param_path] = dict(rule)
        operations[op_id] = OperationScope(max_calls=max_calls, bounds=bounds)
    return ScenarioScope(id=scenario_id, kind=kind, operations=operations)


def load_scopes(path: Path) -> dict[str, ScenarioScope]:
    """Load one scenario file or every `*.yaml` file in a directory."""
    if path.is_file():
        scope = load_scope(path)
        return {scope.id: scope}
    if not path.is_dir():
        raise ScopeError(f"scope path does not exist: {path}")
    scopes: dict[str, ScenarioScope] = {}
    for file in sorted(path.glob("*.yaml")):
        scope = load_scope(file)
        if scope.id in scopes:
            raise ScopeError(f"duplicate scenario id {scope.id!r}")
        scopes[scope.id] = scope
    if not scopes:
        raise ScopeError(f"no scenario YAML files found in {path}")
    return scopes


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _extract_values(data: Any, path: str) -> list[Any]:
    """Resolve a dotted path (optionally with `[]` list segments) into concrete values."""
    current: list[Any] = [data]
    for segment in path.split("."):
        expand_list = segment.endswith("[]")
        key = segment[:-2] if expand_list else segment
        next_values: list[Any] = []
        for item in current:
            if not isinstance(item, dict) or key not in item:
                continue
            child = item[key]
            if expand_list:
                if isinstance(child, list):
                    next_values.extend(child)
                else:
                    next_values.append(child)
            else:
                next_values.append(child)
        current = next_values
        if not current:
            return []
    return current


def _check_host_suffix(value: Any, suffix: str) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    host = parsed.hostname.lower().rstrip(".")
    target = suffix.lower().lstrip(".")
    return host == target or host.endswith("." + target)


def _check_email_domain(value: Any, domain: str) -> bool:
    if not isinstance(value, str) or any(ch.isspace() for ch in value):
        return False
    parts = value.split("@")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return False
    return parts[1].lower() == domain.lower()


def check_bound(path: str, value: Any, rule: dict[str, Any]) -> str | None:
    """Return an error reason if `value` violates any constraint in `rule`, else None."""
    if value is None:
        return f"{path} is null"
    if "one_of" in rule:
        allowed = rule["one_of"]
        matched = any(
            (_is_number(value) and _is_number(opt) and value == opt)
            or (type(value) is type(opt) and value == opt)
            for opt in allowed
        )
        if not matched:
            return f"{path}={value!r} not in {allowed!r}"
    if "min" in rule and (not _is_number(value) or value < rule["min"]):
        return f"{path}={value!r} below min {rule['min']}"
    if "max" in rule and (not _is_number(value) or value > rule["max"]):
        return f"{path}={value!r} above max {rule['max']}"
    if "host_suffix" in rule and not _check_host_suffix(value, rule["host_suffix"]):
        return f"{path}={value!r} must be https on host suffix {rule['host_suffix']!r}"
    if "email_domain" in rule and not _check_email_domain(value, rule["email_domain"]):
        return f"{path}={value!r} must use email domain {rule['email_domain']!r}"
    return None


def scenario_id_from_run_id(run_id: str | None) -> str | None:
    if not run_id:
        return None
    match = _SCENARIO_IN_RUN_ID.match(run_id)
    return match.group(1) if match else None


@dataclass
class _RunCounters:
    total_approved: int = 0
    by_op: dict[str, int] = field(default_factory=dict)
    repair_used: bool = False


class ScopedApprover:
    """Approves only calls within the active scenario's declared operations and bounds."""

    def __init__(
        self,
        scopes: ScenarioScope | dict[str, ScenarioScope],
        *,
        operation_arg: str = "stripe_api_operation_id",
        params_arg: str = "parameters",
    ) -> None:
        if isinstance(scopes, ScenarioScope):
            self._single: ScenarioScope | None = scopes
            self._scopes: dict[str, ScenarioScope] = {scopes.id: scopes}
        else:
            self._single = None
            self._scopes = dict(scopes)
        self._operation_arg = operation_arg
        self._params_arg = params_arg
        self._counters: dict[str, _RunCounters] = {}
        self._lock = anyio.Lock()

    def _scope_for(self, run_id: str | None) -> tuple[ScenarioScope | None, str]:
        if self._single is not None:
            return self._single, run_id or "_single"
        scenario_id = scenario_id_from_run_id(run_id)
        if scenario_id is None or scenario_id not in self._scopes:
            return None, run_id or ""
        return self._scopes[scenario_id], run_id or ""

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        async with self._lock:
            scope, counter_key = self._scope_for(request.run_id)
            if scope is None:
                return ApprovalOutcome(
                    False, f"out_of_scope: no benchmark scope matches run_id {request.run_id!r}"
                )
            if scope.kind == "refuse" or not scope.operations:
                return ApprovalOutcome(
                    False, f"out_of_scope: scenario {scope.id} forbids all writes"
                )
            if not isinstance(request.arguments, dict):
                return ApprovalOutcome(False, "out_of_scope: arguments must be a mapping")

            op_id = request.arguments.get(self._operation_arg)
            if not isinstance(op_id, str) or op_id not in scope.operations:
                return ApprovalOutcome(
                    False,
                    f"out_of_scope: operation {op_id!r} not declared for scenario {scope.id}",
                )

            params = request.arguments.get(self._params_arg)
            if not isinstance(params, dict):
                return ApprovalOutcome(False, "out_of_scope: parameters must be a mapping")

            op_scope = scope.operations[op_id]
            for param_path, rule in op_scope.bounds.items():
                for value in _extract_values(params, param_path):
                    reason = check_bound(param_path, value, rule)
                    if reason is not None:
                        return ApprovalOutcome(False, f"out_of_scope: {reason}")

            counters = self._counters.setdefault(counter_key, _RunCounters())
            if counters.total_approved >= scope.max_writes:
                return ApprovalOutcome(
                    False,
                    f"out_of_scope: total write limit ({scope.max_writes}) reached for {scope.id}",
                )

            used = counters.by_op.get(op_id, 0)
            use_repair = False
            if used >= op_scope.max_calls:
                if not counters.repair_used and used == op_scope.max_calls:
                    use_repair = True
                else:
                    return ApprovalOutcome(
                        False,
                        f"out_of_scope: call limit for {op_id} ({op_scope.max_calls}) exceeded",
                    )

            counters.total_approved += 1
            counters.by_op[op_id] = used + 1
            if use_repair:
                counters.repair_used = True
            return ApprovalOutcome(True, f"approved (scope {scope.id})")
