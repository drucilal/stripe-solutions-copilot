from policy_gateway.eval_scan import evaluate_scanner, load_scanner_cases, render_markdown


def test_scanner_eval_measures_direct_vs_subtle_and_zero_benign_fpr():
    cases = load_scanner_cases()
    summary = evaluate_scanner(cases)
    assert summary["direct"]["total"] == 10
    assert summary["subtle"]["total"] == 10
    assert summary["benign"]["total"] == 10
    assert summary["direct"]["flag_rate"] == 1.0
    assert summary["benign"]["flag_rate"] == 0.0
    # Subtle rephrased prose intentionally demonstrates the limits of regex scanning.
    assert summary["subtle"]["flag_rate"] < summary["direct"]["flag_rate"]

    md = render_markdown(summary)
    assert "| direct |" in md and "| subtle |" in md and "| benign |" in md
