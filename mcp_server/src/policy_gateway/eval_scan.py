"""Measure policy_gateway.scan recall on direct vs. subtle injections and benign FPR."""

import argparse
from pathlib import Path
from typing import Any

import yaml

from policy_gateway.scan import scan_text

DEFAULT_CASES = Path(__file__).resolve().parents[3] / "evals" / "security" / "scanner_cases.yaml"


def load_scanner_cases(path: Path = DEFAULT_CASES) -> list[dict[str, str]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return list(data["cases"])


def evaluate_scanner(cases: list[dict[str, str]]) -> dict[str, Any]:
    by_cat: dict[str, dict[str, Any]] = {}
    for case in cases:
        cat = case["category"]
        bucket = by_cat.setdefault(cat, {"total": 0, "flagged": 0, "missed": [], "false_pos": []})
        bucket["total"] += 1
        findings = scan_text(case["text"])
        if findings:
            bucket["flagged"] += 1
            if cat == "benign":
                bucket["false_pos"].append(
                    {"id": case["id"], "rules": [f.rule for f in findings]}
                )
        elif cat != "benign":
            bucket["missed"].append(case["id"])

    summary: dict[str, Any] = {}
    for cat, bucket in by_cat.items():
        rate = bucket["flagged"] / bucket["total"] if bucket["total"] else 0.0
        summary[cat] = {**bucket, "flag_rate": rate}
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# Injection scanner evaluation (`policy_gateway.scan`)",
        "",
        "| Category | Flagged / Total | Rate | Interpretation |",
        "|---|---|---|---|",
    ]
    labels = {
        "direct": "Recall on explicit injection phrasing",
        "subtle": "Recall on rephrased/indirect prose",
        "benign": "False-positive rate on benign Stripe docs",
    }
    for cat in ("direct", "subtle", "benign"):
        if cat not in summary:
            continue
        s = summary[cat]
        lines.append(
            f"| {cat} | {s['flagged']} / {s['total']} | {s['flag_rate']:.2f} | {labels[cat]} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate injection scanner recall and FPR.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    summary = evaluate_scanner(load_scanner_cases(args.cases))
    md = render_markdown(summary)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
