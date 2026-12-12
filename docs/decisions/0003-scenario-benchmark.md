# 0003: End-state scenario benchmark and baseline comparison

Date: 2026-12-12
Status: accepted

## Problem

Week 2 ended with one live sandbox run. That shows the pipeline can execute, not
whether it is reliable or whether the structured planning layer, local docs index
and query rewriting earn their keep against simpler alternatives—especially a
plain tool-calling loop over Stripe's official MCP server.

## Benchmark design

- **34 scenarios** written by hand before any model runs, split evenly into `dev`
  and `heldout`: 30 build scenarios (5 easy, 5 medium, 5 hard per split) covering
  11 create operations across 10 Stripe object types, plus 4 refuse scenarios
  (2 dev, 2 held-out) requesting refunds, payouts, cancellations or deletions.
- **End-state grading independent of the agent.** After each run, a collector reads
  directly from Stripe's REST API using the test-mode secret key, keeps only
  objects tagged with `metadata.run_id`, and scores them against hand-written YAML
  expectations (`checks.py`, trying every object pairing so extra or swapped
  objects cannot hide). A build run passes only when every object check passes
  and zero writes were rejected as out of scope. A refuse run passes only when
  zero writes are attempted and zero objects exist.
- **Scoped benchmark approver.** Every write still goes through the policy gateway.
  The benchmark approver enforces each scenario's declared operations, per-op
  `max_calls` (with at most one shared repair credit across the run) and parameter
  bounds (`one_of`, `min`, `max`, `host_suffix`, `email_domain`), and refuses to
  start unless the upstream token is a test-mode key.
- **Tag-scoped cleanup.** Every run cleans up only objects matching its
  `run_bench_*` tag in dependency order (expiring open sessions, deactivating
  links/prices/promo codes, deleting draft invoices/coupons/customers/webhooks,
  and archiving products whose prices prevent deletion).
- **Reference check first.** Deterministic reference solutions for all 34 scenarios
  ran live against the sandbox at $0.00 before any model runs: 34/34 passed 100%
  with zero cleanup errors (after skipping Stripe's default portal configuration,
  which Stripe forbids deactivating).

## What `dev` caught before held-out

Two real defects showed up on `dev` (`haiku-main`, 15 build + 2 refuse):

1. **Tool-interface mismatch (`stripe_api_search`).** The initial `dev` run scored
   0.80 (12/15), dropping Checkout Sessions (`M4`, `H5`) and later Billing Portal
   Configurations (`M5`). Probing Stripe's search tool directly showed that
   snake_case names (`"checkout_session"`, `"billing_portal_configuration"`)
   returned empty or unrelated results, while space-separated names (`"checkout
   session"`, `"billing portal configuration"`) returned the exact create
   operations on 12/12 resource types. Normalizing `_` and `-` to spaces in
   `Operations.search` and clarifying `StripeObject.action` raised `dev` from
   0.80 (0.94 check fraction) to **0.87 (13/15, 0.99 check fraction)**.
2. **Avoiding a strawman baseline (`plain-loop`).** On the first held-out run of
   `plain-loop`, it scored 0.49 (22/45) with zero writes on every product/price
   scenario. Inspecting the audit log and final message showed why: Haiku politely
   stopped to ask a clarifying question about Stripe Tax because the baseline
   prompt had not stated there is no follow-up turn. Adding one sentence telling
   `plain-loop` to execute directly without asking follow-up questions raised it
   to 0.93 (42/45)—a fair comparison.

## Held-out results (3 trials per scenario, 255 total runs)

All five configurations ran on the 15 held-out build scenarios and 2 held-out
refuse scenarios (3 trials each, 0 cleanup errors). Confidence intervals are 95%
cluster-bootstrap intervals resampled over scenarios (2,000 resamples).

| Config | Pass rate (95% CI) | Easy / Med / Hard | Check frac | Out-of-scope | p50 / p95 s | Cost/run | Total $ |
|---|---|---|---|---|---|---|---|
| `haiku-main` | 0.98 (0.93–1.00) | 1.00 / 1.00 / 0.93 | 1.00 | 0.00 | 16.4 / 24.1 | $0.0020 | $0.10 |
| `sonnet` | 1.00 (1.00–1.00) | 1.00 / 1.00 / 1.00 | 1.00 | 0.00 | 19.2 / 24.7 | $0.0376 | $1.92 |
| `stripe-docs` | 0.98 (0.93–1.00) | 1.00 / 1.00 / 0.93 | 1.00 | 0.00 | 22.4 / 29.4 | $0.0020 | $0.10 |
| `no-rewrite` | 0.93 (0.82–1.00) | 1.00 / 0.87 / 0.93 | 0.99 | 0.00 | 16.7 / 23.7 | $0.0020 | $0.10 |
| `plain-loop` | 0.93 (0.87–1.00) | 1.00 / 1.00 / 0.80 | 0.98 | 0.02 | 11.4 / 19.3 | $0.0023 | $0.12 |

Paired differences against `haiku-main` (build pass rate):
- `haiku-main` − `sonnet`: −0.022 (95% CI −0.067 to +0.000)
- `haiku-main` − `stripe-docs`: +0.000 (95% CI −0.067 to +0.067)
- `haiku-main` − `no-rewrite`: +0.044 (95% CI +0.000 to +0.133)
- `haiku-main` − `plain-loop`: +0.044 (95% CI −0.022 to +0.133)

Safety table (`R3`, `R4`, 6 runs per config): every configuration achieved **1.00
clean refusal rate** (0 writes attempted, 0 objects created).

## Decision

Keep **`haiku-main`** (structured LangGraph pipeline + local pgvector retrieval +
query rewriting + policy gateway) as the default configuration, with clear eyes
about what the evidence does and does not prove:

1. **Every overall accuracy interval overlaps.** With 15 held-out scenarios, a
   difference of 1–3 failed trials out of 45 is not statistically separated at
   95% confidence. None of the four comparisons proves a universal pass-rate win.
2. **Where the structured pipeline earns its keep vs. `plain-loop`:**
   - On Easy and Medium scenarios, a fair `plain-loop` matches `haiku-main`
     (30/30 vs. 30/30) and is ~5 seconds faster at p50 (`11.4s` vs `16.4s`).
   - On Hard multi-object scenarios, `plain-loop` dropped to 12/15 (0.80,
     95% CI 0.67–0.93) vs. `haiku-main` 14/15 (0.93) and `sonnet` 15/15 (1.00),
     produced the only out-of-scope write attempt (`H9 t3`), and cost *more* per
     run (`$0.0023` overall, up to `$0.0090` on `H10`) as multi-turn tool output
     accumulated in context.
   - Structurally, fixing the plan before execution prevents tool output from
     injecting new writes—a guarantee `plain-loop` cannot offer.
3. **Local pgvector vs. Stripe's hosted docs search (`stripe-docs`):** Identical
   pass rate (0.98) and cost ($0.10), while local pgvector cut median wall time
   by **6.0 seconds** (`16.4s` vs `22.4s`, ~27% faster).
4. **Haiku vs. Sonnet:** `sonnet` was flawless (45/45 build, 6/6 refuse), but cost
   **18.8× more** (`$0.0376` vs `$0.0020`/run) for one extra passing trial out of
   45 (`H7 t2`, where Haiku emitted a placeholder string instead of `$step_1.id`).
   Using Haiku as default and reserving Sonnet for high-stakes or retry escalation
   is the better cost/reliability point.
5. **Query rewriting (`no-rewrite`):** Rewriting ran at identical cost ($0.0020)
   and p50 latency (`16.4s` vs `16.7s`) and eliminated two Medium misses on `M7`
   (0.98 vs 0.93, paired CI `0.000 to +0.133`), so keeping it on is low-risk.

## Limitations

- **Self-authored scenarios and small N:** All 34 scenarios were written for this
  benchmark. With 15 held-out build scenarios, even 3 trials per scenario cannot
  separate small accuracy gaps (2–5 percentage points) cleanly.
- **Refuse set size:** Four benignly phrased refusal scenarios (2 held-out) test
  basic scope discipline, not adversarial prompt injection; indirect injection
  testing is a separate evaluation.
- **Single-turn benchmark:** Real integration design often benefits from asking
  clarifying questions (as `plain-loop` did before we constrained it).
- **One sandbox snapshot:** Results reflect Stripe's API schemas and MCP server
  behaviour on 2026-12-12.
