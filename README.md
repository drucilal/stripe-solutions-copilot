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
| `evals/` | Scenario benchmark and injection tests |
| `web/` | Web app (Next.js) |
| `docs/decisions/` | Design decision records |

## Local setup

1. Copy `.env.example` to `.env` and fill in test-mode keys.
2. Start the database: `docker compose up -d`
3. Run the tests: `cd agent && uv run pytest`
