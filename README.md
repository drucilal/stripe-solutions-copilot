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
| `mcp_server/` | MCP server exposing Stripe test-mode tools |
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

`--method` takes `vector`, `hybrid` or `rerank`, and `--split` takes `dev`, `heldout`
or `all`. The first run downloads the two models. Stripe's docs change, so a fresh
download will not match these numbers exactly.

## Local setup

1. Copy `.env.example` to `.env` and fill in test-mode keys.
2. Start the database: `docker compose up -d`
3. Run the tests: `cd agent && uv run pytest`
