# Stripe Solutions Copilot

Status: in progress.

An agent that turns a customer payment scenario into a Stripe integration
design, builds it in Stripe test mode, and is scored by a benchmark that checks
the resulting objects.

This project is not affiliated with or endorsed by Stripe. It uses only Stripe's
public documentation and test mode.

## Layout

| Folder | Contents |
|---|---|
| `agent/` | Agent service (Python) |
| `mcp_server/` | Policy gateway: an MCP server that sits in front of another MCP server |
| `evals/` | Retrieval test set and results; scenario benchmark and injection tests |
| `web/` | Web app (Next.js) |
| `docs/decisions/` | Design decision records |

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
- Writes carry an idempotency key that the gateway checks itself, because Stripe's MCP
  write tool cannot pass one to Stripe.

Why it is built this way, and what the idempotency check does not cover, is in
[docs/decisions/0002-tool-layer.md](docs/decisions/0002-tool-layer.md).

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
```

One live run so far (sandbox, `claude-haiku-5-5`): a product, a monthly price and a
payment link were created and verified, with four approvals (one call was corrected
after Stripe rejected a parameter), 5 model calls, 13,378 input and 2,227 output
tokens, $0.0034, and 16.6 s of model time. The scenario benchmark that will measure
this properly is the next milestone.

## Local setup

1. Copy `.env.example` to `.env` and fill in test-mode keys. `STRIPE_AGENT_API_KEY` is a
   Stripe agent key for the same sandbox, limited to the objects the policy allows.
2. Start the database: `docker compose up -d`
3. Run the tests: `cd agent && uv run pytest`, then `cd mcp_server && uv run pytest`
