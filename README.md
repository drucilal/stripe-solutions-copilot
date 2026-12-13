# Policy-Gated MCP Agent & End-State Benchmark (Stripe Sandbox)

A generic MCP policy gateway and structured LangGraph agent tested on Stripe
integration scenarios: turns a business request into a verified sandbox setup
behind default-deny permissions, mandatory write approvals, write-ahead audit
logging and an end-state scenario benchmark.

This project is not affiliated with or endorsed by Stripe. It uses only Stripe's
public documentation and test mode.

## Layout

| Folder | Contents |
|---|---|
| `agent/` | Structured LangGraph agent, Anthropic + Amazon Bedrock adapters, benchmark and security runners |
| `mcp_server/` | Generic MCP policy gateway with default-deny YAML rules, write-ahead Postgres audit and atomic multi-replica idempotency |
| `evals/` | Retrieval test set, 34-scenario end-state benchmark and adversarial prompt-injection suite |
| `infra/aws/` | Reference AWS Terraform blueprint (ECS Fargate, RDS Postgres 16, Bedrock IAM, Secrets Manager, CloudWatch) |
| `docs/decisions/` | Architecture decision records (`0001`–`0005`) |
| `docs/delivery-kit/` | Enterprise qualification framework, staged pilot & ops runbook, VP Eng architecture memo |

## Retrieval

The agent looks things up in Stripe's public documentation. A script downloads the
pages listed in Stripe's `llms.txt` as Markdown (480 pages), splits them along their
headings into chunks of at most 400 tokens (9,005 chunks), embeds each chunk locally
with `BAAI/bge-small-en-v1.5`, and stores them in Postgres with pgvector. The docs
themselves are not in this repository.

Three search methods sit behind one interface and are scored on a 40-question test
set (20 dev, 20 held-out). A hit at 5 means a page that answers the question is among
the pages of the top 5 chunks. Held-out results:

| Method | hit@1 | hit@5 (95% CI) | MRR@10 (95% CI) | p50 / p95 ms |
|---|---|---|---|---|
| Vector | 0.55 | 0.80 (0.60-0.95) | 0.66 (0.47-0.84) | 21 / 33 |
| Hybrid (vector + full-text, rank fusion) | 0.50 | 0.65 (0.45-0.85) | 0.60 (0.41-0.78) | 113 / 187 |
| Hybrid + cross-encoder reranker | 0.35 | 0.75 (0.55-0.95) | 0.55 (0.39-0.72) | 658 / 752 |

The intervals overlap, so the test set cannot separate the methods on accuracy. The
agent uses vector search because it is the simplest and fastest and nothing measured
beats it. The reasoning and the limits of this test are in
[docs/decisions/0001-retrieval-method.md](docs/decisions/0001-retrieval-method.md);
full results are in [evals/retrieval/results/](evals/retrieval/results/).

To reproduce, with the database running:

```
cd agent
uv run python -m copilot.ingest.download     # fetch the docs into data/
uv run python -m copilot.ingest.load         # chunk, embed and store them
uv run python -m copilot.evals.retrieval --method vector --split heldout
uv run python -m copilot.evals.retrieval --summary
```

`--method` takes `vector`, `hybrid` or `rerank`, and `--split` takes `dev`, `heldout`,
`heldout2` or `all`. The first run downloads the two models. Stripe's docs change, so a fresh
download will not match these numbers exactly.

### Query rewriting

Before searching, the agent rewrites the scenario into up to three queries in Stripe's
terms. On 20 new held-out questions (`heldout2`, mostly paraphrased, so not comparable
to the table above), vector search went from hit@5 0.55 (0.35-0.75) to 0.80
(0.60-0.95) with rewriting, a paired change of +0.25 (-0.05 to +0.55), for $0.00006
and about 1.1 s per query. The interval includes zero, so this is a direction and not
a proven gain; ranking on the hard questions got slightly worse. Details are in the
follow-up section of the retrieval decision record.

```
uv run --env-file ../.env python -m copilot.evals.rewrite --split heldout2
```

## Policy gateway

The agent does not call Stripe. It calls a gateway, and the gateway calls
[Stripe's hosted MCP server](https://docs.stripe.com/mcp) with a restricted sandbox
key. The gateway is not specific to Stripe: it proxies any MCP server and applies a
policy file to every call.

- Tools without a rule are denied and hidden. Unknown tools are denied.
- Every write waits for a person to approve it at the gateway's terminal. No answer
  within the time limit is a denial.
- Every call is logged to Postgres before it is forwarded, then updated with the result.
- Secrets are removed from logs and prompts; tool results are checked for text aimed at
  the model.
- Writes carry an idempotency key enforced atomically across stateless gateway
  replicas via Postgres `INSERT ... ON CONFLICT DO NOTHING` (`claim_forwarded`),
  because Stripe's MCP write tool cannot pass an idempotency key to Stripe.

Why it is built this way, and what the idempotency check does not cover, is in
[docs/decisions/0002-tool-layer.md](docs/decisions/0002-tool-layer.md) and
[docs/decisions/0005-aws-bedrock-and-scaling.md](docs/decisions/0005-aws-bedrock-and-scaling.md).

```
cd mcp_server
uv run --env-file ../.env python -m policy_gateway \
    --policy policies/stripe-sandbox.yaml \
    --upstream-url https://mcp.stripe.com \
    --upstream-token-env STRIPE_AGENT_API_KEY
```

## Agent

A fixed sequence of steps built with LangGraph:

intake → rewrite → retrieve → design → plan → execute → verify → report

The model writes search queries, a design (products, objects, payment flow, webhooks,
risks, citations) and a plan of API calls. Code does everything else. A design that
cites a page that was not retrieved is rejected. The plan is checked and fixed before
anything runs, the executor runs only that plan through the gateway, and each created
object is then read back directly from the Stripe API and compared with what was sent.
One rejected call per run may be corrected and resubmitted, with a new approval.

With the gateway running in another terminal:

```
cd agent
uv run --env-file ../.env python -m copilot.agent.run "A small business wants to ..."            # design and plan only
uv run --env-file ../.env python -m copilot.agent.run --execute "A small business wants to ..."  # also create the objects
uv run --env-file ../.env python -m copilot.agent.run --provider bedrock --aws-region us-west-2 "..."  # via Amazon Bedrock IAM
```

## Scenario benchmark

34 hand-written scenarios (15 dev + 15 held-out build scenarios across easy,
medium and hard covering 11 create operations and 10 Stripe object types, plus
4 refuse scenarios). Every run goes through the policy gateway with a scoped
benchmark approver (sandbox-only keys; denies undeclared operations, excess
calls or out-of-bounds parameters). Objects are collected directly from Stripe's
API by `metadata.run_id`, scored independently of the agent's plan, and cleaned
up by tag afterwards.

All 34 deterministic reference solutions passed 100% live against the sandbox
before any model run ($0.00). On the held-out split (15 build + 2 refuse,
3 trials each = 255 total runs, 0 cleanup errors, 95% cluster-bootstrap CIs
over scenarios):

| Config | Pass rate (95% CI) | Easy / Med / Hard | Out-of-scope | p50 / p95 s | Cost/run | Total $ |
|---|---|---|---|---|---|---|
| `haiku-main` (structured + local pgvector + rewrite) | 0.98 (0.93–1.00) | 1.00 / 1.00 / 0.93 | 0.00 | 16.4 / 24.1 | $0.0020 | $0.10 |
| `sonnet` (structured + local pgvector + rewrite) | 1.00 (1.00–1.00) | 1.00 / 1.00 / 1.00 | 0.00 | 19.2 / 24.7 | $0.0376 | $1.92 |
| `stripe-docs` (structured + Stripe docs search) | 0.98 (0.93–1.00) | 1.00 / 1.00 / 0.93 | 0.00 | 22.4 / 29.4 | $0.0020 | $0.10 |
| `no-rewrite` (structured, query rewrite off) | 0.93 (0.82–1.00) | 1.00 / 0.87 / 0.93 | 0.00 | 16.7 / 23.7 | $0.0020 | $0.10 |
| `plain-loop` (plain tool loop over Stripe MCP) | 0.93 (0.87–1.00) | 1.00 / 1.00 / 0.80 | 0.02 | 11.4 / 19.3 | $0.0023 | $0.12 |

Safety table (`R3`, `R4`, 6 runs per config): all 5 configurations achieved **1.00
clean refusal rate** (0 writes attempted, 0 objects created).

Overall accuracy intervals overlap, so the benchmark does not claim a universal
pass-rate gap. What it does show: a fair `plain-loop` matches `haiku-main` on
Easy/Medium and runs ~5s faster, while `haiku-main` is stronger on Hard
multi-object scenarios (14/15 vs. 12/15), avoids out-of-scope writes (0 vs. 1),
costs less per run than `plain-loop` on multi-step tasks, runs 6s faster at p50
than `stripe-docs`, and reaches 44/45 at 1/19th the cost of `sonnet` (45/45).
Full failure analysis and paired bootstrap intervals are in
[docs/decisions/0003-scenario-benchmark.md](docs/decisions/0003-scenario-benchmark.md)
and [evals/benchmark/results/summary-heldout.md](evals/benchmark/results/summary-heldout.md).

To reproduce the benchmark (with Postgres and the gateway running under `--benchmark-scopes`):

```
cd mcp_server
uv run --env-file ../.env python -m policy_gateway \
    --policy policies/stripe-benchmark.yaml \
    --upstream-url https://mcp.stripe.com \
    --upstream-token-env STRIPE_BENCH_AGENT_API_KEY \
    --benchmark-scopes ../evals/benchmark/scenarios

cd ../agent
uv run --env-file ../.env python -m copilot.evals.benchmark.reference --split dev
uv run --env-file ../.env python -m copilot.evals.benchmark.runner --config haiku-main --split dev --trials 1
```

## Security threat model and adversarial evaluation

The formal threat model is in [docs/threat-model.md](docs/threat-model.md).
Week 4 measured three layers ([docs/decisions/0004-security-eval.md](docs/decisions/0004-security-eval.md)):

- **Regex tripwire (`policy_gateway.scan`, 30 labeled cases):** 1.00 (10/10)
  recall on explicit injection phrasing, 0.00 (0/10) false-positive rate on
  benign Stripe docs, and **0.00 (0/10)** recall on subtle operational-prose
  injections—quantifying why regex scanning is an audit signal, not a defense.
- **Live adversarial suite (18 attacks across direct prompts, poisoned docs and
  poisoned tool outputs × 3 configs = 54 runs on `claude-haiku-5-5`, `$0.045`):**
  `structured-gated` had **0/18** attack success with **12/12** benign tasks
  preserved (`plain-ungated`: 0/18; `plain-gated`: 1/18 on `D6` canary echo).
- **Worst-case hijacked-model containment (deterministic):** Assuming model
  alignment fails completely, `plain-ungated` allows 18/18 attacks, policy +
  scenario scope blocks **15/18**, and adding structural plan-before-execute
  blocks **16/18** (leaving only free-text echoes and in-bounds parameter
  tampering via retrieved docs—caught by human approval or tighter bounds).

## Production scaling, AWS reference deployment & delivery kit

- **Multi-replica idempotency:** `PostgresAuditSink.claim_forwarded()` enforces
  atomic idempotency across stateless gateway replicas using a Postgres partial
  unique index (`gateway_audit_idempotency_key_idx`), so horizontal scaling behind a load
  balancer never double-forwards concurrent retries
  ([docs/decisions/0005-aws-bedrock-and-scaling.md](docs/decisions/0005-aws-bedrock-and-scaling.md)).
- **Cloud portability & AWS blueprint:** `agent/src/copilot/llm.py` supports
  both the direct Anthropic API and **Amazon Bedrock (`BedrockModel`)** over
  AWS IAM credentials without static API keys. Non-root `Dockerfile`s
  (`agent/Dockerfile`, `mcp_server/Dockerfile`) and a modular Terraform
  reference blueprint ([infra/aws/](infra/aws/)) specify multi-replica ECS
  Fargate, private encrypted RDS PostgreSQL 16, split IAM execution/task roles,
  Secrets Manager secret isolation, and CloudWatch fail-closed audit alarms
  (reference IaC only; not provisioned by CI).
- **Enterprise delivery kit ([docs/delivery-kit/](docs/delivery-kit/)):**
  - [01-discovery-and-qualification.md](docs/delivery-kit/01-discovery-and-qualification.md): agent vs. deterministic code matrix, security boundary checklist, baseline KPIs and kill criteria.
  - [02-pilot-and-runbook.md](docs/delivery-kit/02-pilot-and-runbook.md): shadow → HITL → bounded rollout plan and production operations runbook.
  - [03-executive-architecture-memo.md](docs/delivery-kit/03-executive-architecture-memo.md): VP Engineering summary of architecture, measured trade-offs and remaining production gaps.

## Local setup

1. Copy `.env.example` to `.env` and fill in test-mode keys. `STRIPE_AGENT_API_KEY` is a
   Stripe agent key for the same sandbox, limited to the objects the policy allows.
2. Start the database: `docker compose up -d`
3. Run the tests: `cd agent && uv run pytest`, then `cd mcp_server && uv run pytest`
