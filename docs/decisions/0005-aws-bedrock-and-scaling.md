# 0005: Multi-replica idempotency, Amazon Bedrock adapter and AWS scaling architecture

Date: 2026-12-13
Status: accepted

## Problem

ADR 0002 established a fail-closed MCP policy gateway with write-ahead audit
logging and gateway-enforced idempotency, but left two production gaps:

1. **Single-process idempotency race:** `PolicyGateway` originally serialized
   concurrent calls sharing an `idempotency_key` using an in-process
   `anyio.Lock` plus a separate `find_forwarded()` read followed by a
   `record()` write. Across two or more stateless gateway replicas behind a
   load balancer, two simultaneous retries with the same `idempotency_key`
   could both observe no prior row, both record `pending`, and both forward
   the write upstream to Stripe MCP (which does not accept a Stripe
   `Idempotency-Key` header).
2. **Cloud deployment & provider portability:** Running strictly against the
   direct Anthropic API with a static `ANTHROPIC_API_KEY` does not fit
   enterprise AWS environments that require IAM-based model access, private
   VPC networking, Secrets Manager credential isolation, and reproducible
   infrastructure-as-code.

## Decisions

### 1. Atomic Postgres distributed claim for multi-replica idempotency

`AuditSink` now exposes `claim_forwarded(entry) -> int | None`.

- **`PostgresAuditSink.claim_forwarded()`** executes a single atomic statement
  against the partial unique index `gateway_audit_idempotency_key_idx`
  (`ON gateway_audit (idempotency_key) WHERE idempotency_key IS NOT NULL AND status NOT IN ('blocked', 'replayed')`):

  ```sql
  INSERT INTO gateway_audit (...)
  VALUES (...)
  ON CONFLICT (idempotency_key)
      WHERE idempotency_key IS NOT NULL AND status NOT IN ('blocked', 'replayed')
  DO NOTHING
  RETURNING id
  ```

- If an integer row `id` is returned, this replica owns the write and forwards upstream.
- If `None` is returned, another replica already claimed that key. The
  gateway fetches the winning row via `find_forwarded(key)`:
  - If status is `ok` or `tool_error` with matching tool/arguments hash and a
    stored result, the cached sanitized result is replayed with a `replayed`
    audit row and no upstream call.
  - If status is `pending` or `failed` (in-flight on another replica or
    uncertain upstream outcome), or if the arguments differ, the gateway
    blocks with an explicit idempotency error rather than risking a duplicate
    Stripe object.
- **Why keep `self._keyed = anyio.Lock()` as well?** Within a single process,
  the local lock lets a second concurrent caller wait until the first finishes
  and receive a clean cached `replayed` response instead of an in-flight
  conflict error. Across replicas, Postgres enforces the hard uniqueness
  guarantee (verified by `test_two_gateway_replicas_racing_on_same_key_forward_only_once`
  and `test_claim_forwarded_is_atomic_on_postgres_partial_index`).
- **Residual limit:** Because the upstream MCP server itself cannot pass a
  Stripe `Idempotency-Key` header, a crash *after* Stripe creates an object
  but *before* the gateway updates the row from `pending` to `ok`
  still leaves a `pending` row. Blocking retries on `pending` prevents blind
  duplicates, and operators reconcile `pending` rows via the runbook
  (`docs/delivery-kit/02-pilot-and-runbook.md`).

### 2. Amazon Bedrock provider adapter (`BedrockModel`)

`agent/src/copilot/llm.py` adds `BedrockModel` (wrapping
`anthropic.AsyncAnthropicBedrock`) behind the existing `ModelClient` protocol
and exposes `--provider anthropic|bedrock` and `--aws-region` in
`copilot.agent.run`.

- **IAM over static keys:** On AWS ECS Fargate, the agent authenticates to
  Bedrock via its ECS task IAM role (`bedrock:InvokeModel` and
  `bedrock:InvokeModelWithResponseStream` scoped to Claude model/inference
  profile ARNs). No static `ANTHROPIC_API_KEY` is stored or rotated.
- **Consistent accounting and prompt caching:** `BedrockModel` sends the
  Bedrock cross-region inference profile ID (`BEDROCK_MODEL_ID` overrideable)
  while preserving the logical model name (`claude-haiku-5-5`,
  `claude-sonnet-5-5`) in `ModelCall` and `model_calls`, keeping cost
  accounting, `SHARED_PREFIX` ephemeral prompt caching, and structured
  output parsing (`messages.parse`) identical across providers.
- **Trade-off vs. direct Anthropic API:** Bedrock brings VPC/IAM governance,
  AWS billing consolidation, and regional data residency, at the cost of
  managing Bedrock model access enablement, per-region inference profiles,
  and occasional SDK/pricing lag relative to the direct API.

### 3. Reference AWS Terraform blueprint (`infra/aws/`) and containerization

Added non-root `uv`-locked `Dockerfile`s for `agent/` and `mcp_server/` plus
modular Terraform (`infra/aws/{variables,iam,main,outputs}.tf`) targeting:

- **ECS Fargate (`desired_count = 2` for `policy-gateway`):** Stateless
  horizontal scaling made safe by atomic Postgres `claim_forwarded()`.
- **Split IAM execution & task roles:** Separate `gateway_execution` and
  `agent_execution` roles ensure even the ECS control plane cannot mount
  `STRIPE_AGENT_API_KEY` into an agent container, while only `agent_task`
  can invoke Bedrock.
- **Encrypted private RDS PostgreSQL 16:** Serves both the `pgvector`
  documentation index and `gateway_audit`, reachable only from the ECS task
  security group.
- **Fail-closed alerting:** CloudWatch metric filter + alarm triggers on any
  `policy-gateway: audit` error log so audit-store outages page immediately.

## Production gaps explicitly deferred

1. **Async HITL approval service:** `TerminalApprover` works for local CLI
   sessions; multi-operator production deployments should replace it with an
   async approval queue (e.g., Slack interactive webhook or internal ticket
   queue backed by Postgres state with signed approver identity and TTL).
2. **Service-to-service authentication:** Inside the private VPC, the gateway
   should additionally validate short-lived OIDC/JWT caller tokens (or mTLS
   via AWS App Mesh / VPC Lattice) and stamp `caller_id` into `gateway_audit`.
3. **Live AWS deployment validation:** `infra/aws/` is a reference IaC
   blueprint; it is not provisioned in CI or live AWS accounts.
