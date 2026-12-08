"""The audit log: one row per call, written before the call is forwarded."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

BLOCKED, PENDING, OK, TOOL_ERROR, FAILED = "blocked", "pending", "ok", "tool_error", "failed"
SCHEMA = Path(__file__).with_name("schema.sql")


@dataclass
class AuditEntry:
    tool: str
    decision: str
    reason: str
    arguments: Any
    arguments_sha256: str
    status: str
    run_id: str | None = None
    kind: str | None = None
    rule: str | None = None
    approval: str | None = None
    method: str | None = None
    path: str | None = None
    # filled in by record_result
    result_summary: str | None = None
    injection_flags: list[dict] = field(default_factory=list)
    latency_ms: int | None = None


class AuditSink(Protocol):
    async def record_decision(self, entry: AuditEntry) -> int: ...

    async def record_result(
        self,
        entry_id: int,
        *,
        status: str,
        result_summary: str | None,
        injection_flags: list[dict],
        latency_ms: int,
    ) -> None: ...


class InMemoryAuditSink:
    """Keeps rows in a list. For tests and for trying the gateway without a database."""

    def __init__(self) -> None:
        self.rows: list[AuditEntry] = []

    async def record_decision(self, entry: AuditEntry) -> int:
        self.rows.append(entry)
        return len(self.rows) - 1

    async def record_result(self, entry_id: int, **result: Any) -> None:
        for name, value in result.items():
            setattr(self.rows[entry_id], name, value)


class PostgresAuditSink:
    def __init__(self, conn: psycopg.AsyncConnection) -> None:
        self._conn = conn

    @classmethod
    async def connect(cls, database_url: str) -> "PostgresAuditSink":
        # autocommit: each row must be durable before the gateway acts on it
        conn = await psycopg.AsyncConnection.connect(database_url, autocommit=True)
        await conn.execute(SCHEMA.read_text(encoding="utf-8"))
        return cls(conn)

    async def close(self) -> None:
        await self._conn.close()

    async def record_decision(self, entry: AuditEntry) -> int:
        row = asdict(entry)
        cursor = await self._conn.execute(
            """
            INSERT INTO gateway_audit
                (run_id, tool, kind, decision, rule, reason, approval, method, path,
                 arguments, arguments_sha256, status)
            VALUES
                (%(run_id)s, %(tool)s, %(kind)s, %(decision)s, %(rule)s, %(reason)s,
                 %(approval)s, %(method)s, %(path)s, %(arguments)s, %(arguments_sha256)s,
                 %(status)s)
            RETURNING id
            """,
            {**row, "arguments": Jsonb(entry.arguments)},
        )
        return (await cursor.fetchone())[0]

    async def record_result(
        self,
        entry_id: int,
        *,
        status: str,
        result_summary: str | None,
        injection_flags: list[dict],
        latency_ms: int,
    ) -> None:
        await self._conn.execute(
            """
            UPDATE gateway_audit
            SET status = %s, result_summary = %s, injection_flags = %s, latency_ms = %s,
                completed_at = now()
            WHERE id = %s
            """,
            (status, result_summary, Jsonb(injection_flags), latency_ms, entry_id),
        )
