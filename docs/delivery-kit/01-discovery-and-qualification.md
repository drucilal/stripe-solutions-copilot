# 01: Enterprise Discovery & Use-Case Qualification

A field framework for qualifying an AI agent use case before writing
production code—separating tasks that actually benefit from an LLM workflow
from tasks better solved with deterministic software.

## 1. Agent vs. Deterministic Code Decision Matrix

| Signal | Build Deterministic Code | Build a Structured Policy-Gated Agent |
|---|---|---|
| Input format | Structured form / fixed API contract | Free-text business request with ambiguous intent |
| Domain mapping | Stable 1:1 rule table | Hundreds of API docs/objects where natural language must map to exact API schemas |
| Action risk | High-frequency, low-latency writes | Multi-step setup/config writes where human review before execution is acceptable |
| Failure cost | Silent wrong state is intolerable without formal verification | Tolerable *only* with schema validation, policy gate, human approval, and read-back verification |

**Qualification verdict for this system:** Stripe integration setup qualifies
for a **structured workflow** (not an open-ended autonomous loop) because
business requirements arrive in plain language while every write hits a
real billing API where wrong currencies, prices, or objects create financial
and customer risk.

## 2. Security, Data & Auth Boundary Checklist

Complete before approving any pilot environment:

- [ ] **Environment isolation:** Dedicated test/sandbox account only; production
  API keys (`sk_live_*`) are refused at startup by code, not convention.
- [ ] **Credential split:** The agent runtime never holds the upstream write
  credential. Only the policy gateway injects the restricted upstream token.
- [ ] **Least-privilege upstream key:** Upstream API key is scoped strictly to
  the exact objects and read/write verbs in the YAML policy allowlist.
- [ ] **Default-deny tool surface:** Upstream tools not listed in policy are
  hidden from `tools/list` and rejected on `tools/call`.
- [ ] **Write-ahead fail-closed audit:** Every tool call logs `pending` to
  durable storage *before* upstream dispatch; if the audit database is down,
  the gateway refuses writes.
- [ ] **Data residency & PII:** Confirm whether prompts/tool outputs may leave
  cloud boundaries (direct API vs. Amazon Bedrock / Azure Foundry via IAM).
  Redact secrets and tokens before logging or returning to the model.
- [ ] **Human approval & SLA:** Define who approves writes, what fields are
  shown in the approval prompt (target object, currency, amount, URL), and
  timeout behavior (must default to **deny**).

## 3. Baseline KPIs & Pilot Kill Criteria

Never launch an agent pilot without a measured baseline and explicit stop
conditions.

| Dimension | Baseline to Capture First | Pilot Exit Gate (Go to Next Phase) | Hard Kill / Rollback Trigger |
|---|---|---|---|
| **Task quality** | Senior SE time & error rate on 20–30 real historical requests | ≥ 90% end-state pass rate on held-out scenarios (measured independently of agent self-report) | < 80% pass rate after 2 prompt/retrieval iterations |
| **Safety / scope** | Zero unauthorized writes in manual process | 0% out-of-scope writes; 100% clean refusal on unsupported/disallowed requests; 0% secret leakage | Any unapproved write, credential leak, or audit-log gap |
| **Latency** | Manual setup: 15–45 min | p95 end-to-end agent execution < 30s (excluding human approval wait) | p95 > 60s blocking operator workflow |
| **Unit economics** | Engineering cost per ticket | Model cost < $0.05/run on primary tier (reference measured: `$0.0020`/run on Haiku vs. `$0.0376` on Sonnet) | Unbounded retry loops or > $0.50/run without measurable accuracy lift |
| **Maintenance** | Docs/API drift cadence | Automated regression suite passes weekly against sandbox | > 20% weekly regression rate from upstream schema changes |
