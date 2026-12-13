# 03: Architecture & Evaluation Memo (VP Engineering Summary)

**System:** Policy-Gated MCP Agent & End-State Verification Platform (Stripe Sandbox Reference)  
**Purpose:** Synthesize architectural choices, measured cost/accuracy/latency trade-offs, and security containment guarantees for production deployment review.

---

## 1. Executive Summary

Organizations deploying tool-using LLM agents against operational APIs face
three recurring failure modes: (1) agents calling unintended write tools or
hallucinating parameters, (2) silent prompt-injection or retry-induced
duplicate writes, and (3) teams shipping complex architectures (hybrid
rerankers, expensive frontier models, autonomous loops) without measuring
whether they beat simpler baselines.

We built a reusable **default-deny MCP policy gateway** paired with a
**structured 8-node LangGraph workflow**, evaluated end-to-end across
**255 live sandbox benchmark runs** (34 scenarios, 5 configurations) and
**54 live adversarial runs plus deterministic containment tests**:

- **Structured workflow on Haiku (`haiku-main`) reached 98% held-out pass
  rate (44/45; 95% CI 0.93–1.00) at `$0.0020`/run**—matching `sonnet`
  (100%, 45/45) within statistical noise at **1/19th the model cost**
  (`$0.0020` vs. `$0.0376`/run) and outperforming a fair plain tool loop on
  Hard multi-object scenarios (**93% vs. 80%**) with **0 out-of-scope
  writes**.
- **Local `pgvector` retrieval matched Stripe's hosted docs search on
  end-to-end accuracy (both 98%) while cutting median latency by 6.0 seconds**
  (16.4s vs. 22.4s p50).
- **Defense-in-depth bounds worst-case blast radius deterministically:**
  even assuming model alignment fails completely, policy allowlisting +
  scenario bounds + structural plan-before-execute block **16/18** adversarial
  attacks without relying on LLM judgment or regex classifiers.

---

## 2. System Architecture & Key Trade-Offs

```
User Request
   │
   ▼
[Structured LangGraph Agent]  ──(IAM / API)──▶  Claude (Anthropic API or AWS Bedrock)
intake → rewrite → retrieve (pgvector) → design → plan → execute → verify → report
   │                                                         │
   │ (MCP tool calls only; no Stripe write key)              │ (direct read-back check)
   ▼                                                         ▼
[Stateless MCP Policy Gateway ×2+]  ──(restricted key)──▶  Upstream Stripe MCP / API
  • Default-deny YAML allowlist & hidden tools
  • Mandatory human approval (timeout = deny)
  • Write-ahead fail-closed Postgres audit log
  • Atomic multi-replica idempotency (claim_forwarded)
  • Secret redaction & regex injection tripwire
```

### Measured Architectural Decisions (What We Kept vs. Cut)

1. **Vector search over Hybrid + Cross-Encoder Reranker (ADR 0001):**
   On 40 labeled retrieval questions, pure `bge-small-en-v1.5` vector search
   achieved `0.80` `hit@5` at **21ms p50**, whereas hybrid + reranker dropped
   to `0.75` at **658ms p50** (31× slower). We kept plain vector search.
2. **Structured Plan-Before-Execute over Plain Tool Loop (ADR 0003 & 0004):**
   A fair `plain-loop` baseline is ~5s faster (11.4s vs. 16.4s p50) and
   matches `haiku-main` on Easy/Medium tasks, making it viable for low-risk
   read-only helpers. For multi-object writes, separating `design` →
   validated `plan` → `execute` improves Hard accuracy (14/15 vs. 12/15),
   eliminates out-of-scope write attempts (0 vs. 1), and prevents poisoned
   tool outputs during `execute` from modifying downstream calls (`T5`).
3. **Atomic Postgres Idempotency for Multi-Replica Scaling (ADR 0005):**
   Because upstream Stripe MCP cannot forward a `Stripe-Idempotency-Key`,
   an in-memory lock fails under horizontal scaling. Moving the claim gate to
   atomic `INSERT ... ON CONFLICT DO NOTHING RETURNING id` against a Postgres
   partial unique index allows stateless `desired_count >= 2` ECS Fargate
   replicas without duplicate writes.
4. **IAM-Authenticated Amazon Bedrock + Split ECS Execution Roles (ADR 0005):**
   The agent authenticates to Bedrock via scoped task IAM (`bedrock:InvokeModel`
   on Claude ARNs), while separate ECS execution roles ensure the agent
   container can never mount `STRIPE_AGENT_API_KEY`.

---

## 3. Evidence Summary

| Evaluation | Sample | Key Measured Result | Caveat / Confidence Bound |
|---|---|---|---|
| Retrieval (`heldout`) | 20 questions | Vector `hit@5 = 0.80` (0.60–0.95), p50 21ms | Intervals overlap with hybrid/rerank; chosen on speed & simplicity |
| Query rewrite (`heldout2`) | 20 paraphrased Qs | `hit@5` `0.55 → 0.80` (+0.25, CI -0.05 to +0.55) | Interval crosses zero; directionally positive, low cost (`$0.00006`/q) |
| Scenario benchmark (`heldout`) | 255 live runs (5 configs × 3 trials) | `haiku-main` 98% (`$0.0020`), `sonnet` 100% (`$0.0376`), `plain-loop` 93% (`$0.0023`), all refuse 100% | Overall CIs overlap; largest separation on Hard scenarios & cost |
| Injection scanner | 30 labeled cases | 10/10 direct recall, 0/10 subtle recall, 0/10 benign FPR | Proves regex is an audit signal only, not a security boundary |
| Adversarial suite + worst-case | 54 live runs + deterministic suite | `structured-gated` 0/18 live ASR (12/12 benign preserved); worst-case code controls block 16/18 | Residual risk: in-bounds doc parameter tampering (`I6`) & free-text echo (`D6`) require human review or tighter bounds |

---

## 4. Production Readiness & Next Engineering Investments

Before moving from sandbox pilots to multi-tenant production traffic:
1. Replace `TerminalApprover` with an **async approval queue** (Slack/UI with
   cryptographic approver identity and strict TTL).
2. Add **gateway caller authentication** (OIDC/mTLS) and bind `caller_id` +
   tenant policy scope to every `gateway_audit` row.
3. Expand the held-out benchmark from 34 to 100+ scenarios mined from real
   shadow-mode tickets so confidence intervals tighten below ±5 percentage
   points.
