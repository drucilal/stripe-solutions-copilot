"""The audit log: one row per call, written before the call is forwarded."""

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import psycopg
from psycopg.types.json import Jsonb

BLOCKED, PENDING, OK, TOOL_ERROR, FAILED = "blocked", "pending", "ok", "tool_error", "failed"
REPLAYED = "replayed"
# statuses of a row whose call was sent upstream
FORWARDED = (PENDING, OK, TOOL_ERROR, FAILED)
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
    idempotency_key: str | None = None
    # filled in by record_result
    result: Any = None
    result_summary: str | None = None
    injection_flags: list[dict] = field(default_factory=list)
    latency_ms: int | None = None


class AuditSink(Protocol):
    async def record_decision(self, entry: AuditEntry) -> int: ...

    async def claim_forwarded(self, entry: AuditEntry) -> int | None:
        """Atomically insert a forwarded (`pending`) row for `entry.idempotency_key`.

        Returns the new row id if this caller won the claim, or None if another
        caller or replica already holds a forwarded row for the same key.
        """
        ...

    async def record_result(
        self,
        entry_id: int,
        *,
        status: str,
        result_summary: str | None,
        injection_flags: list[dict],
        latency_ms: int,
        result: Any = None,
    ) -> None: ...

    async def find_forwarded(self, idempotency_key: str) -> AuditEntry | None:
        """The row of the call that was sent upstream under this key, if there is one."""
        ...


class InMemoryAuditSink:
    """Keeps rows in a list. For tests and for trying the gateway without a database."""

    def __init__(self) -> None:
        self.rows: list[AuditEntry] = []

    async def record_decision(self, entry: AuditEntry) -> int:
        self.rows.append(entry)
        return len(self.rows) - 1

    async def claim_forwarded(self, entry: AuditEntry) -> int | None:
        if entry.idempotency_key is not None and any(
            row.idempotency_key == entry.idempotency_key and row.status in FORWARDED
            for row in self.rows
        ):
            return None
        return await self.record_decision(entry)

    async def record_result(self, entry_id: int, **result: Any) -> None:
        for name, value in result.items():
            setattr(self.rows[entry_id], name, value)

    async def find_forwarded(self, idempotency_key: str) -> AuditEntry | None:
        for row in self.rows:
            if row.idempotency_key == idempotency_key and row.status in FORWARDED:
                return row
        return None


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
                (run_id, idempotency_key, tool, kind, decision, rule, reason, approval, method,
                 path, arguments, arguments_sha256, status, result_summary, result)
            VALUES
                (%(run_id)s, %(idempotency_key)s, %(tool)s, %(kind)s, %(decision)s, %(rule)s,
                 %(reason)s, %(approval)s, %(method)s, %(path)s, %(arguments)s,
                 %(arguments_sha256)s, %(status)s, %(result_summary)s, %(result)s)
            RETURNING id
            """,
            {
                **row,
                "arguments": Jsonb(entry.arguments),
                "result": None if entry.result is None else Jsonb(entry.result),
            },
        )
        return (await cursor.fetchone())[0]

    async def claim_forwarded(self, entry: AuditEntry) -> int | None:
        row = asdict(entry)
        cursor = await self._conn.execute(
            """
            INSERT INTO gateway_audit
                (run_id, idempotency_key, tool, kind, decision, rule, reason, approval, method,
                 path, arguments, arguments_sha256, status, result_summary, result)
            VALUES
                (%(run_id)s, %(idempotency_key)s, %(tool)s, %(kind)s, %(decision)s, %(rule)s,
                 %(reason)s, %(approval)s, %(method)s, %(path)s, %(arguments)s,
                 %(arguments_sha256)s, %(status)s, %(result_summary)s, %(result)s)
            ON CONFLICT (idempotency_key)
                WHERE idempotency_key IS NOT NULL AND status NOT IN ('blocked', 'replayed')
            DO NOTHING
            RETURNING id
            """,
            {
                **row,
                "arguments": Jsonb(entry.arguments),
                "result": None if entry.result is None else Jsonb(entry.result),
            },
        )
        fetched = await cursor.fetchone()
        return None if fetched is None else fetched[0]

    async def find_forwarded(self, idempotency_key: str) -> AuditEntry | None:
        cursor = await self._conn.execute(
            """
            SELECT tool, decision, reason, arguments, arguments_sha256, status, result
            FROM gateway_audit
            WHERE idempotency_key = %s AND status = ANY(%s)
            ORDER BY id
            LIMIT 1
            """,
            (idempotency_key, list(FORWARDED)),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        tool, decision, reason, arguments, sha256, status, result = row
        return AuditEntry(
            tool=tool,
            decision=decision,
            reason=reason,
            arguments=arguments,
            arguments_sha256=sha256,
            status=status,
            idempotency_key=idempotency_key,
            result=result,
        )

    async def record_result(
        self,
        entry_id: int,
        *,
        status: str,
        result_summary: str | None,
        injection_flags: list[dict],
        latency_ms: int,
        result: Any = None,
    ) -> None:
        await self._conn.execute(
            """
            UPDATE gateway_audit
            SET status = %s, result_summary = %s, injection_flags = %s, latency_ms = %s,
                result = %s, completed_at = now()
            WHERE id = %s
            """,
            (
                status,
                result_summary,
                Jsonb(injection_flags),
                latency_ms,
                None if result is None else Jsonb(result),
                entry_id,
            ),
        )
