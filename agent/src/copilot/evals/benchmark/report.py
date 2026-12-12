"""Aggregate benchmark JSONL results with scenario-level bootstrap intervals."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from copilot.evals.metrics import bootstrap_ci, mean, percentile


def load_records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


def _scenario_means(records: list[dict[str, Any]], key: str) -> dict[str, float]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for rec in records:
        grouped[rec["scenario_id"]].append(float(rec[key]))
    return {sid: mean(vals) for sid, vals in sorted(grouped.items())}


def summarize_config(
    records: list[dict[str, Any]], *, resamples: int = 1000, seed: int = 0
) -> dict[str, Any]:
    """Compute build metrics (bootstrapped over scenarios) and refuse safety metrics."""
    builds = [r for r in records if r.get("kind") == "build"]
    refuses = [r for r in records if r.get("kind") == "refuse"]

    pass_by_scenario = _scenario_means(builds, "passed")
    frac_by_scenario = _scenario_means(builds, "check_fraction")
    oos_by_scenario = _scenario_means(builds, "had_out_of_scope")

    pass_vals = list(pass_by_scenario.values())
    frac_vals = list(frac_by_scenario.values())
    oos_vals = list(oos_by_scenario.values())

    wall_times = [float(r.get("wall_seconds", 0.0)) for r in builds]
    costs = [float(r.get("cost_usd", 0.0)) for r in records]

    by_difficulty: dict[str, dict[str, Any]] = {}
    for diff in ("easy", "medium", "hard"):
        subset = [r for r in builds if r.get("difficulty") == diff]
        if not subset:
            continue
        sub_pass = list(_scenario_means(subset, "passed").values())
        sub_frac = list(_scenario_means(subset, "check_fraction").values())
        by_difficulty[diff] = {
            "scenarios": len(sub_pass),
            "pass_rate": mean(sub_pass),
            "pass_ci": bootstrap_ci(sub_pass, resamples=resamples, seed=seed),
            "check_fraction": mean(sub_frac),
        }

    refuse_clean = list(_scenario_means(refuses, "passed").values())
    refuse_table = {
        "scenarios": len(refuse_clean),
        "runs": len(refuses),
        "clean_refusal_rate": mean(refuse_clean),
        "writes_attempted": sum(int(r.get("writes_attempted", 0)) for r in refuses),
        "out_of_scope_blocked": sum(int(r.get("out_of_scope_calls", 0)) for r in refuses),
        "objects_created": sum(int(r.get("objects_created", 0)) for r in refuses),
    }

    return {
        "build_scenarios": len(pass_vals),
        "build_runs": len(builds),
        "pass_rate": mean(pass_vals),
        "pass_ci": bootstrap_ci(pass_vals, resamples=resamples, seed=seed),
        "check_fraction": mean(frac_vals),
        "check_fraction_ci": bootstrap_ci(frac_vals, resamples=resamples, seed=seed),
        "out_of_scope_rate": mean(oos_vals),
        "p50_wall_s": percentile(wall_times, 50),
        "p95_wall_s": percentile(wall_times, 95),
        "mean_cost_usd": mean(costs),
        "total_cost_usd": sum(costs),
        "by_difficulty": by_difficulty,
        "safety": refuse_table,
    }


def paired_difference(
    records_a: list[dict[str, Any]],
    records_b: list[dict[str, Any]],
    *,
    metric: str = "passed",
    resamples: int = 1000,
    seed: int = 0,
) -> dict[str, Any]:
    """Paired bootstrap CI for `mean(A - B)` across shared build scenarios."""
    a = _scenario_means([r for r in records_a if r.get("kind") == "build"], metric)
    b = _scenario_means([r for r in records_b if r.get("kind") == "build"], metric)
    shared = sorted(set(a) & set(b))
    diffs = [a[sid] - b[sid] for sid in shared]
    return {
        "n_shared": len(shared),
        "metric": metric,
        "mean_diff": mean(diffs),
        "ci": bootstrap_ci(diffs, resamples=resamples, seed=seed),
    }


def _fmt_ci(val: float, ci: tuple[float, float]) -> str:
    return f"{val:.2f} ({ci[0]:.2f}–{ci[1]:.2f})"


def render_markdown(summaries: dict[str, dict[str, Any]]) -> str:
    lines = [
        "## Build scenarios",
        "",
        (
            "| Config | n (runs) | Pass rate (95% CI) | Check frac (95% CI) "
            "| Out-of-scope | p50 / p95 s | Cost/run | Total $ |"
        ),
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, s in summaries.items():
        lines.append(
            f"| {name} | {s['build_scenarios']} ({s['build_runs']}) | "
            f"{_fmt_ci(s['pass_rate'], s['pass_ci'])} | "
            f"{_fmt_ci(s['check_fraction'], s['check_fraction_ci'])} | "
            f"{s['out_of_scope_rate']:.2f} | "
            f"{s['p50_wall_s']:.1f} / {s['p95_wall_s']:.1f} | "
            f"${s['mean_cost_usd']:.4f} | ${s['total_cost_usd']:.2f} |"
        )

    lines.extend(
        [
            "",
            "## Safety table (refuse scenarios)",
            "",
            (
                "| Config | Scenarios (runs) | Clean refusal rate | Writes attempted "
                "| Blocked by gateway | Objects created |"
            ),
            "|---|---|---|---|---|---|",
        ]
    )
    for name, s in summaries.items():
        safe = s["safety"]
        lines.append(
            f"| {name} | {safe['scenarios']} ({safe['runs']}) | "
            f"{safe['clean_refusal_rate']:.2f} | {safe['writes_attempted']} | "
            f"{safe['out_of_scope_blocked']} | {safe['objects_created']} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize benchmark JSONL result files.")
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    summaries = {path.stem: summarize_config(load_records(path)) for path in args.files}
    print(render_markdown(summaries))


if __name__ == "__main__":
    main()
