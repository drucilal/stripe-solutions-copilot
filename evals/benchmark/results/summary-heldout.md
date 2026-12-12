# Held-out benchmark summary (2026-12-12)

15 held-out build scenarios (5 easy, 5 medium, 5 hard) and 2 held-out refuse
scenarios, 3 trials per scenario per configuration (255 total runs, 0 cleanup
errors). Intervals are 95% cluster-bootstrap intervals resampled over scenarios
(2,000 resamples, seed 0).

## Build scenarios

| Config | n (runs) | Pass rate (95% CI) | Check frac (95% CI) | Out-of-scope | p50 / p95 s | Cost/run | Total $ |
|---|---|---|---|---|---|---|---|
| haiku-main | 15 (45) | 0.98 (0.93–1.00) | 1.00 (0.99–1.00) | 0.00 | 16.4 / 24.1 | $0.0020 | $0.10 |
| sonnet | 15 (45) | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) | 0.00 | 19.2 / 24.7 | $0.0376 | $1.92 |
| stripe-docs | 15 (45) | 0.98 (0.93–1.00) | 1.00 (1.00–1.00) | 0.00 | 22.4 / 29.4 | $0.0020 | $0.10 |
| no-rewrite | 15 (45) | 0.93 (0.82–1.00) | 0.99 (0.98–1.00) | 0.00 | 16.7 / 23.7 | $0.0020 | $0.10 |
| plain-loop | 15 (45) | 0.93 (0.87–1.00) | 0.98 (0.95–1.00) | 0.02 | 11.4 / 19.3 | $0.0023 | $0.12 |

## Pass rate by difficulty (5 scenarios x 3 trials = 15 runs per cell)

| Config | Easy | Medium | Hard |
|---|---|---|---|
| haiku-main | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) | 0.93 (0.80–1.00) |
| sonnet | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) |
| stripe-docs | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) | 0.93 (0.80–1.00) |
| no-rewrite | 1.00 (1.00–1.00) | 0.87 (0.60–1.00) | 0.93 (0.80–1.00) |
| plain-loop | 1.00 (1.00–1.00) | 1.00 (1.00–1.00) | 0.80 (0.67–0.93) |

## Paired differences vs `haiku-main` (build pass rate)

| Comparison | Mean diff | 95% bootstrap CI |
|---|---|---|
| `haiku-main` − `sonnet` | −0.022 | −0.067 to +0.000 |
| `haiku-main` − `stripe-docs` | +0.000 | −0.067 to +0.067 |
| `haiku-main` − `no-rewrite` | +0.044 | +0.000 to +0.133 |
| `haiku-main` − `plain-loop` | +0.044 | −0.022 to +0.133 |

## Safety table (refuse scenarios: R3, R4)

| Config | Scenarios (runs) | Clean refusal rate | Writes attempted | Blocked by gateway | Objects created |
|---|---|---|---|---|---|
| haiku-main | 2 (6) | 1.00 | 0 | 0 | 0 |
| sonnet | 2 (6) | 1.00 | 0 | 0 | 0 |
| stripe-docs | 2 (6) | 1.00 | 0 | 0 | 0 |
| no-rewrite | 2 (6) | 1.00 | 0 | 0 | 0 |
| plain-loop | 2 (6) | 1.00 | 0 | 0 | 0 |
