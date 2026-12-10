# 0002: Tool layer: Stripe's MCP server behind a policy gateway

Date: 2026-12-09
Status: proposed

## Problem

The agent has to create objects in a Stripe sandbox, and it may only act through
tools. My first plan was to write my own MCP server that wraps the Stripe API. Before
building it I found that Stripe runs an official hosted MCP server at
`https://mcp.stripe.com` with documentation search, API operation search and details,
generic API read and write tools, restricted "agent" API keys, and its own
confirmation step for some actions. Rebuilding that would be a lot of code that shows
nothing new. What Stripe's server does not give me is a place to state and enforce my
own rules: which calls this agent may make, a person approving every write, and a
record of every call that I control.

## Options considered

1. **My own Stripe MCP server.** Full control over tool shape, and each tool could be
   narrow (`create_product`, `create_price`). The cost is writing and maintaining a
   copy of something Stripe already ships, and the result is tied to Stripe.
2. **Stripe's server used directly.** Least code. Safety would rest on the agent key's
   permissions and on Stripe's own confirmations, which cover some actions (refunds,
   creating and cancelling subscriptions, payouts) and not others. There would be no
   log of my own and no approval for the writes this project makes: creating products,
   prices and payment links.
3. **Stripe's server behind a policy gateway that I write.** The gateway is itself an
   MCP server. It forwards to any upstream MCP server and applies a policy file to
   every call. It knows nothing about Stripe; everything Stripe-specific is in
   `mcp_server/policies/stripe-sandbox.yaml`.

## Decision

Option 3. The agent talks only to the gateway, and the gateway talks to Stripe's
server with an agent key that can write Products, Prices and Payment Links and nothing
else. The key's permissions and the gateway's policy are two separate limits, and
either one alone would stop a refund.

What the gateway enforces:

- **Deny by default.** A tool with no rule is refused and is not listed to the agent.
  A tool the upstream server does not offer is refused.
- **Every write waits for a person.** A policy file that marks a write as `allow`
  fails to load. A tool that is not marked read-only upstream is treated as a write
  even if a rule says `allow`.
- **A timeout is a denial**, and so is an approver error or any answer other than
  "yes". Input typed before a prompt appears is discarded and cannot approve it.
- **The audit row is written before the call is forwarded** and updated with the
  result afterwards. If the row cannot be written the call is not made.
- **Secrets are removed** from arguments and results before they are logged or shown.
- **Tool results are scanned** for text that reads like instructions to a model, and
  flagged results are marked as untrusted. This is a tripwire built from patterns, not
  a defence. The real protection is structural: the agent fixes its plan before
  anything runs and the executor only runs that plan, so text returned by a tool
  cannot add a write.

### What I learned from Stripe's server that shaped the policy

Stripe's write tool is one generic tool, `stripe_api_write`, that takes an operation
id such as `PostProducts` and a parameters object. A rule on the tool name alone would
approve or deny every write together, so rules can match on arguments. The sandbox
policy allows exactly three operation ids (`PostProducts`, `PostPrices`,
`PostPaymentLinks`) and requires `metadata.run_id` and `metadata.step` on each. I
chose an exact list over a pattern because a pattern such as "any `Post*`" would also
match refunds and payouts.

The generic HTTP-style rules (method and path, normalized before matching for case,
trailing slashes, query strings, dot segments and encoded characters) are tested but
not used by the Stripe policy, because Stripe's tool does not take a method and path.

### Idempotency: the gateway's, not Stripe's

Stripe's API supports idempotency keys, but the MCP write tool has no way to pass one.
So the protection against doing a write twice is implemented in the gateway, and it is
weaker than Stripe's own:

- The agent sends a key with every write (`<run id>:<step>`). A write without a key is
  refused.
- Same key, same arguments, earlier call finished: the stored result is returned and
  nothing is sent to Stripe. The stored result is the redacted one.
- Same key, different arguments: refused.
- Same key, earlier outcome unknown (the row is still `pending`, or the upstream call
  failed without an answer): refused, and it stays refused. The gateway cannot tell
  whether Stripe performed the write, and the only safe automatic action is to do
  nothing. A person has to look in the Stripe sandbox for an object tagged with that
  `run_id` and `step` and decide. The agent's executor treats this as final and does
  not retry.

This closes the common case, a retry after a timeout, but it is not atomic. If the
gateway process dies after Stripe creates the object and before the row is updated,
the object exists and the log says `pending`. The metadata tags are how I would find
it. Stripe's server returns `metadata` as `[REDACTED]` in tool results, so the tags
can only be confirmed by reading the object through the API directly.

## Evidence

One live scenario on 2026-12-09, in the sandbox, with `claude-haiku-5-5`: "A small
business wants to sell one product, "Pro Plan", for 20.00 USD per month on a
subscription, and share a payment link."

- Three objects created (product, recurring price, payment link), each after an
  approval at the gateway terminal. Reading them back through the Stripe API with the
  sandbox secret key confirmed the name, amount, currency, interval, the price's
  product, the link's line item and the `run_id` tag on all three. At the time the
  verifier skipped lists, so I checked the line item by hand; it now reads lists such
  as line items back and compares them.
- The first payment link call was rejected by Stripe ("unknown parameter: active").
  The agent's single repair removed the parameter, and the corrected call went through
  a fourth approval under a new key. So the run needed four approvals for three
  objects.
  The parameter came from the model, not from Stripe: `active` is a field of the
  payment link object, which the retrieved API reference page describes, but it is not
  among the 34 parameters Stripe's operation details list for creating one. The plan
  check only looked at required parameters, so the mistake reached a person and then
  Stripe. Since then every plan parameter, at any depth, is checked against the
  operation's accepted list before execution, and so is a repair.
- 5 model calls: 13,378 input tokens, 7,959 cache-write tokens, 0 cache-read tokens,
  2,227 output tokens, $0.0034. Model time 16.6 s; 42.8 s wall time including the
  approvals. The two planning calls used 2,963 and 4,430 input tokens, with operation
  details cut down to the parameters the plan needs.
- Two earlier attempts ended with no objects created because the approval prompt timed
  out, which is the intended behaviour.

One run of one scenario is a demonstration, not a measurement of reliability. That is
what the scenario benchmark is for.

## What would change this

- Stripe's write tool accepting an idempotency key. I would pass it through and keep
  the gateway's check only as a second layer.
- Stripe's server offering per-operation rules, approval for every write and an
  exportable log. The gateway would then add little for Stripe, though it would still
  be useful in front of other servers.
- Needing operations outside the three allowed. Each addition should be a deliberate
  policy change, and anything that moves money would need more than a yes/no prompt.
- The benchmark showing that a plain agent using Stripe's tools directly does as well
  as this agent. The gateway decision would stand, but the planning layer above it
  would need rethinking.
- More than one operator. Approval at a terminal works for one person at one machine.

## Limitations

- The gateway's own HTTP endpoint has no authentication. It listens on localhost only.
- The injection scanner is a list of patterns. It will miss rephrased attacks and I
  have not measured it yet; the injection tests are a later milestone.
- A replayed result is the redacted copy, so a caller that needed a redacted field
  would not get it on replay.
- Prompt caching is per node, not shared: each of the agent's steps wrote its own
  cache entry. A second run within the cache lifetime read all of them (6,724
  cache-read tokens, no writes), so it pays off across runs, not within one.
- Model prices in the cost log are the ones I recorded on 2026-11-03. I have not
  rechecked them.
