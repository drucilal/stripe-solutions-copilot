# 02: Staged Pilot Plan & Production Operations Runbook

## Part A: Three-Stage Rollout Plan

### Stage 1 — Shadow Mode (Weeks 1–2, Zero Writes)
- Run the agent in `--design-only` / plan-only mode alongside solutions
  engineers handling real sandbox requests.
- Compare generated designs and API plans against what engineers actually
  built; log retrieval misses (`hit@5`), citation rejections, and schema
  validation catches.
- **Exit gate:** ≥ 90% of plans rated "executable with minor or no edits" by
  engineers; zero hallucinated citations passing code validation.

### Stage 2 — Human-in-the-Loop Sandbox Execution (Weeks 3–4)
- Enable `--execute` against isolated sandboxes with mandatory human approval
  on every write and strict gateway allowlist + parameter bounds.
- Track approval acceptance rate, single-repair recovery rate, post-write
  read-back verification mismatches, and p50/p95 latency.
- **Exit gate:** ≥ 95% end-state verification pass rate; 0 out-of-scope
  writes; 0 unresolved `pending` idempotency rows; operator approval burden
  rated net-positive.

### Stage 3 — Bounded Multi-Replica Rollout (Weeks 5+)
- Deploy stateless `policy-gateway` (`desired_count >= 2`) backed by RDS
  PostgreSQL atomic `claim_forwarded()` and async approval workflow (Slack /
  internal portal replacing CLI `TerminalApprover`).
- Gate every model, prompt, policy, or upstream MCP upgrade behind the
  automated scenario benchmark + deterministic hijacked-model containment
  suite in CI.

---

## Part B: Operations Runbook

### 1. Alert: `AuditLogErrors > 0` (Fail-Closed Audit Store Outage)
- **Symptom:** CloudWatch alarm `*-audit-errors` fires; gateway logs
  `policy-gateway: audit ...`; all tool calls fail closed (`blocked`).
- **Impact:** Zero risk of unaudited writes (by design), but agent execution
  is halted.
- **Triage:**
  1. Check RDS PostgreSQL connectivity, CPU, storage, and connection count.
  2. Verify `DATABASE_URL` secret rotation didn't invalidate ECS task credentials.
  3. Confirm `gateway_audit` table and `gateway_audit_idempotency_key_idx` partial unique index exist.
- **Recovery:** Restore DB health or roll ECS tasks to pick up rotated secret;
  do **not** disable audit logging to restore availability.

### 2. Stuck `pending` Idempotency Row (Crash Between Upstream Write and Audit Update)
- **Symptom:** Retry returns `blocked: idempotency key <key> has an unfinished or failed prior attempt`.
- **Why:** A gateway replica crashed or timed out after dispatching to
  upstream Stripe MCP but before updating `gateway_audit.status` from
  `pending` to `ok`.
- **Triage & Recovery:**
  1. Query `gateway_audit` by `idempotency_key` and `run_id` to inspect
     `tool`, `arguments`, and `created_at`.
  2. Check Stripe sandbox directly (filtering by `metadata[run_id]`) to verify
     whether the object was actually created upstream.
  3. **If created:** Do not re-run the write; reconcile the downstream plan
     using the created Stripe object ID.
  4. **If not created:** Issue a new run/step with a fresh `idempotency_key`
     (never delete audit rows—append-only history is required for forensics).

### 3. Upstream Schema / Docs Drift (Stripe API or MCP Change)
- **Symptom:** Sudden spike in executor validation errors, `repair` node
  triggers, or verification mismatches in weekly sandbox regression runs.
- **Triage & Recovery:**
  1. Run `copilot.evals.benchmark.reference --split dev` (deterministic, $0
     LLM cost). If reference solutions fail, upstream Stripe API/MCP changed
     (not the LLM).
  2. Refresh local docs index (`copilot.ingest.download` → `copilot.ingest.load`)
     and inspect failing OpenAPI parameter diffs in `agent/src/copilot/agent/operations.py`.
  3. Patch schema normalization/mappings, add a unit test, and re-run the
     reference suite before resuming live LLM runs.

### 4. Injection Tripwire Spike (`jsonb_array_length(injection_flags) > 0`)
- **Symptom:** Increased `gateway_audit` rows with non-empty `injection_flags`.
- **Triage:**
  1. Inspect `tool` and sanitized `result_summary` in `gateway_audit`.
     Remember ADR 0004: regex scanning has 0% FPR on benign Stripe docs, so
     hits warrant investigation, while subtle injections will not trigger it.
  2. Verify whether the call was part of a benign doc/customer string or a
     poisoned external source.
  3. Confirm no out-of-policy writes occurred by checking subsequent rows for
     the same `run_id`.

### 5. Model Spend Spike or Provider Throttling
- **Symptom:** Run costs approach budget cap or latency spikes from `429`
  retries.
- **Triage & Recovery:**
  1. Inspect `model_calls` grouped by `node` and `model` to check cache hit
     ratio (`cache_read_tokens / (input_tokens + cache_read_tokens)`). A drop
     in cache hits usually indicates accidental edits inside `SHARED_PREFIX`.
  2. Enforce hard `--max-spend` / per-run token budgets and keep Haiku as the
     default tier (`$0.0020`/run vs. Sonnet `$0.0376`/run) unless a specific
     hard workflow requires escalation.
  3. If regional Bedrock throttling occurs, switch `BEDROCK_MODEL_ID` to a
     cross-region inference profile or fail over to `--provider anthropic`.
