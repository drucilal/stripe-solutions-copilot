# AWS Reference Deployment (Terraform)

Reference infrastructure for running the agent and multi-replica MCP policy
gateway on AWS using **ECS Fargate**, **RDS PostgreSQL 16 (pgvector +
`gateway_audit`)**, **Amazon Bedrock (Claude via IAM)**, **Secrets Manager**,
and **CloudWatch**.

## Key Security Boundaries

- **Separated credentials:** Only the `policy-gateway` task receives
  `STRIPE_AGENT_API_KEY`; only the `agent` task role has `bedrock:InvokeModel`
  (scoped to Claude model/inference-profile ARNs, with no static Anthropic API key).
- **Multi-replica idempotency:** The gateway service sets `desired_count = 2`.
  Atomic `INSERT ... ON CONFLICT DO NOTHING` (`claim_forwarded`) against the
  RDS Postgres partial unique index ensures concurrent replicas never forward
  the same `idempotency_key` upstream twice.
- **Private networking:** RDS is encrypted at rest (`publicly_accessible = false`)
  and accepts connections only from the ECS task security group.
- **Observability:** CloudWatch metric filter + alarm alerts immediately if the
  fail-closed audit store reports any write/read failure.

## Notes

- This directory is a reference IaC blueprint—no live AWS resources are
  provisioned by CI or local tests.
- To enable `pgvector` on RDS Postgres after provisioning, run
  `CREATE EXTENSION IF NOT EXISTS vector;` before running `copilot.ingest.load`.
- Interactive terminal approvals do not apply inside headless ECS tasks;
  multi-operator production use replaces `TerminalApprover` with an async
  approval queue (see `docs/decisions/0005-aws-bedrock-and-scaling.md`).
