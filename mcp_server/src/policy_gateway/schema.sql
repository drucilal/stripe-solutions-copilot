-- One row per tool call that reached the gateway, including denied ones.
-- The row is inserted when the decision is made, before anything is sent
-- upstream, and updated once with the outcome.
CREATE TABLE IF NOT EXISTS gateway_audit (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at       timestamptz NOT NULL DEFAULT now(),
    completed_at     timestamptz,
    run_id           text,
    tool             text NOT NULL,
    kind             text,                -- read, write, or NULL when no rule says
    decision         text NOT NULL,       -- what the policy said: allow, approve, deny
    rule             text,
    reason           text NOT NULL,
    approval         text,                -- approved, denied, timeout, approver error; NULL if not asked
    method           text,
    path             text,
    arguments        jsonb NOT NULL,      -- redacted
    arguments_sha256 text NOT NULL,       -- of the arguments before redaction
    -- blocked: never sent upstream. pending: sent, outcome not recorded yet.
    -- ok / tool_error: upstream answered. failed: the call itself broke, so a
    -- write may or may not have happened.
    status           text NOT NULL CHECK (status IN ('blocked', 'pending', 'ok', 'tool_error', 'failed')),
    result_summary   text,                -- redacted and truncated
    injection_flags  jsonb NOT NULL DEFAULT '[]',
    latency_ms       integer
);

CREATE INDEX IF NOT EXISTS gateway_audit_run_id_idx ON gateway_audit (run_id);
