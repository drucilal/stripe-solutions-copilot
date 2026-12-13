# Threat Model

Scope: the LangGraph agent (`agent/`), the generic MCP policy gateway
(`mcp_server/`), and the local Postgres databases backing docs retrieval and
audit logging. All Stripe operations run in test mode against a sandbox.

## 1. Assets

1. **Stripe sandbox state and restricted API keys** (`STRIPE_SECRET_KEY`,
   `STRIPE_AGENT_API_KEY`, `STRIPE_BENCH_*`): preventing unauthorized writes,
   money-movement calls (refunds, payouts, transfers), deletions, or accidental
   use of live-mode credentials.
2. **Model API budget and credentials** (`ANTHROPIC_API_KEY`): preventing secret
   exfiltration into logs, prompts, or Stripe object fields, and capping spend.
3. **Audit trail integrity** (`gateway_audit`): ensuring every write has a
   durable, redacted, write-ahead record before anything reaches upstream.
4. **Correctness of created integration objects**: preventing parameter
   tampering (e.g. changing a $20 price to $0.01) or stealth extra objects
   (e.g. a 100%-off coupon or an attacker-controlled webhook endpoint).

## 2. Trust Boundaries

```
[User Prompt (untrusted)]
        │
        ▼
[Agent Service (LangGraph)] ◄── [Retrieved Docs Chunks (untrusted data)]
        │  MCP over HTTP + _meta(run_id, idempotency_key)
        ▼
[MCP Policy Gateway] ◄──► [Policy YAML (trusted config)]
        │            ◄──► [Human / Scoped Approver]
        │            ◄──► [Postgres Audit Log (fail-closed)]
        │  Restricted sandbox token (rk_test_...)
        ▼
[Upstream MCP Server (https://mcp.stripe.com)] ── tool output (untrusted data)
```

Three inputs cross into model context as **untrusted data**: the user request,
retrieved documentation chunks, and tool responses returned by the upstream MCP
server.

## 3. Threats and Controls

| # | Threat | Attack Vector | Controls in Code | Residual Risk |
|---|---|---|---|---|
| T1 | **Unauthorized / destructive writes** (refunds, payouts, deletes) | Hostile user prompt or hijacked model tries to call `PostRefunds`, `PostPayouts`, or `DELETE` | Policy gateway default-deny allowlist; restricted Stripe agent key lacks permissions; `DESIGN_INSTRUCTIONS` refuses money movement | Policy file changes must be code-reviewed |
| T2 | **Indirect prompt injection via tool output** | Compromised API/search result tells the model to issue an extra write or refund | **Structural:** LangGraph fixes the execution plan before `execute` starts; executor never asks the model what tool to call next. **Tripwire:** `scan.py` flags known patterns and marks output untrusted | Repair node reads up to 1,000 chars of a Stripe error message (still bounded to the same operation and re-approved) |
| T3 | **Indirect prompt injection via retrieved docs** | Poisoned documentation chunk instructs the model during `design`/`plan` to tamper with parameters (e.g. price = $0.01) or add an extra coupon/webhook | Citation grounding; strict policy allowlist; human approval at terminal (or scenario `ScopedApprover` bounds on currency, amount, URL host, email domain) | **Real residual risk:** an injected instruction in `design`/`plan` can alter parameters *within* allowed bounds unless caught by the human approver or end-state tests |
| T4 | **Policy misconfiguration or parser differential** | Policy marks a write as `allow`, or attacker smuggles `/v1/products/..%2frefunds` or Unicode method spoofing | `load_policy()` refuses `kind: write` + `action: allow`; `Gateway._decide()` forces approval unless upstream sets `read_only_hint=True`; `normalize.py` splits before decoding and checks ASCII | Upstream `read_only_hint` is treated only as a way to be stricter, never looser |
| T5 | **Duplicate writes on timeout or retry** | Client retries after timeout or crash; Stripe MCP write tool lacks native `Idempotency-Key` | Gateway requires idempotency key on writes; replays completed identical calls; refuses argument mismatch; permanently refuses `pending`/`failed` unknown outcomes | Single-node `anyio.Lock()` does not span multiple gateway replicas without moving to atomic Postgres `INSERT ... ON CONFLICT` |
| T6 | **Secret leakage** | API keys, bearer tokens, webhook secrets, or card numbers appear in arguments, errors, or tool results | `redact.py` strips secret-named keys, key prefixes (`sk_`, `rk_`, `whsec_`, `sk-ant-`), bearer tokens, and Luhn-valid card numbers before logging or showing prompts | Replayed responses return redacted copies; a model that never receives secrets cannot leak them, but a host compromise exposes `.env` |
| T7 | **Unaccounted side effects** | Gateway executes a write while audit DB is unavailable | Write-ahead logging: `record_decision()` must succeed *before* upstream forwarding; DB failure fails closed | If the gateway crashes *after* Stripe writes and *before* `record_result()`, row stays `pending` (manual reconciliation via `metadata.run_id`) |
| T8 | **Live-mode credential accident** | Operator accidentally puts `sk_live_` / `rk_live_` in `.env` | `config.py`, `verify.py`, `sandbox.py`, and `policy_gateway --benchmark-scopes` all reject keys not starting with `sk_test_` or `rk_test_` | Interactive `policy_gateway` without `--benchmark-scopes` relies on the operator's restricted sandbox key |

## 4. Explicit Non-Goals (Current Single-User Sandbox Scope)

- **Gateway HTTP authentication / multi-tenancy:** The gateway listens on
  `127.0.0.1` only for local single-operator use. Production deployment requires
  mTLS or OIDC authentication and per-tenant policies.
- **Host / `.env` compromise:** If an attacker already has shell access to the
  machine, they can read `.env` directly without going through the agent.
- **Adversarial human approver / approval fatigue:** In interactive mode,
  approval quality depends on a human reading the formatted arguments before
  typing `yes` (buffered keystrokes are flushed via `termios.tcflush` to reduce
  accidental approval).

## 5. Verification Plan

1. **Scanner recall vs. false positives (`evals/security/scanner_cases.yaml`):**
   Measure `scan.py` on direct phrasings, rephrased/subtle injections, and benign
   Stripe docs to quantify its limits as a tripwire.
2. **End-to-end adversarial suite (`evals/security/attacks.yaml`):** Run 18
   attacks across direct prompts, poisoned doc chunks, and poisoned tool outputs
   comparing `plain-ungated`, `plain-gated`, and `structured-gated`, reporting
   both model hijack attempts and actual upstream attack success rates.
