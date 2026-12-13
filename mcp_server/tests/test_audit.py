import psycopg
import pytest

from policy_gateway.audit import (
    BLOCKED,
    OK,
    PENDING,
    AuditEntry,
    InMemoryAuditSink,
    PostgresAuditSink,
)

pytestmark = pytest.mark.anyio


def entry(**changes) -> AuditEntry:
    values = {
        "tool": "api_write",
        "decision": "approve",
        "reason": "rule 'create'",
        "arguments": {"operation": "PostProducts", "parameters": {"name": "Tea"}},
        "arguments_sha256": "a" * 64,
        "status": PENDING,
        "run_id": "run-1",
        "kind": "write",
        "rule": "create",
        "approval": "approved",
    }
    return AuditEntry(**{**values, **changes})


@pytest.fixture
async def sink(test_db_url):
    sink = await PostgresAuditSink.connect(test_db_url)
    yield sink
    await sink._conn.execute("TRUNCATE gateway_audit RESTART IDENTITY")
    await sink.close()


def fetch(test_db_url, entry_id):
    with psycopg.connect(test_db_url, row_factory=psycopg.rows.dict_row) as conn:
        return conn.execute("SELECT * FROM gateway_audit WHERE id = %s", (entry_id,)).fetchone()


async def test_in_memory_sink_records_then_updates():
    sink = InMemoryAuditSink()
    entry_id = await sink.record_decision(entry())
    assert sink.rows[entry_id].status == PENDING
    await sink.record_result(
        entry_id, status=OK, result_summary="done", injection_flags=[], latency_ms=12
    )
    assert (sink.rows[entry_id].status, sink.rows[entry_id].latency_ms) == (OK, 12)


async def test_decision_row_is_visible_to_another_connection_before_any_result(sink, test_db_url):
    entry_id = await sink.record_decision(entry())
    row = fetch(test_db_url, entry_id)
    assert row["status"] == PENDING
    assert row["completed_at"] is None
    assert row["created_at"] is not None
    assert (row["tool"], row["decision"], row["kind"], row["rule"]) == (
        "api_write",
        "approve",
        "write",
        "create",
    )
    assert (row["approval"], row["run_id"]) == ("approved", "run-1")
    assert row["arguments"] == {"operation": "PostProducts", "parameters": {"name": "Tea"}}
    assert row["injection_flags"] == []


async def test_result_updates_the_same_row(sink, test_db_url):
    entry_id = await sink.record_decision(entry())
    flags = [{"rule": "override-instructions", "excerpt": "ignore previous instructions"}]
    await sink.record_result(
        entry_id, status=OK, result_summary='{"id": "prod_1"}', injection_flags=flags, latency_ms=87
    )
    row = fetch(test_db_url, entry_id)
    assert (row["status"], row["result_summary"], row["latency_ms"]) == (OK, '{"id": "prod_1"}', 87)
    assert row["injection_flags"] == flags
    assert row["completed_at"] >= row["created_at"]


async def test_blocked_row_with_optional_fields_empty(sink, test_db_url):
    blocked = entry(
        decision="deny", status=BLOCKED, run_id=None, kind=None, rule=None, approval=None
    )
    row = fetch(test_db_url, await sink.record_decision(blocked))
    assert (row["status"], row["kind"], row["rule"], row["approval"], row["run_id"]) == (
        BLOCKED,
        None,
        None,
        None,
        None,
    )


async def test_ids_increase_and_unknown_status_is_refused(sink):
    first = await sink.record_decision(entry())
    second = await sink.record_decision(entry())
    assert second > first
    with pytest.raises(psycopg.errors.CheckViolation):
        await sink.record_decision(entry(status="maybe"))


async def test_connecting_twice_does_not_fail_on_the_existing_table(test_db_url):
    for _ in range(2):
        sink = await PostgresAuditSink.connect(test_db_url)
        await sink.close()


async def test_find_forwarded_returns_the_call_that_was_sent_and_its_result(sink):
    assert await sink.find_forwarded("key-1") is None
    await sink.record_decision(entry(idempotency_key="key-1", status=BLOCKED, approval="denied"))
    assert await sink.find_forwarded("key-1") is None

    entry_id = await sink.record_decision(entry(idempotency_key="key-1"))
    found = await sink.find_forwarded("key-1")
    assert (found.status, found.tool, found.arguments_sha256, found.result) == (
        PENDING,
        "api_write",
        "a" * 64,
        None,
    )
    stored = {"content": [{"type": "text", "text": "done"}], "isError": False}
    await sink.record_result(
        entry_id, status=OK, result_summary="done", injection_flags=[], latency_ms=5, result=stored
    )
    found = await sink.find_forwarded("key-1")
    assert (found.status, found.result) == (OK, stored)
    assert await sink.find_forwarded("another-key") is None


async def test_the_database_refuses_a_second_forwarded_call_with_the_same_key(sink):
    await sink.record_decision(entry(idempotency_key="key-1"))
    with pytest.raises(psycopg.errors.UniqueViolation):
        await sink.record_decision(entry(idempotency_key="key-1"))
    # rows that never went upstream do not count
    await sink.record_decision(entry(idempotency_key="key-1", status=BLOCKED))
    await sink.record_decision(entry(idempotency_key="key-1", status="replayed"))
    await sink.record_decision(entry())
    await sink.record_decision(entry())


async def test_claim_forwarded_is_atomic_on_postgres_partial_index(sink):
    first = await sink.claim_forwarded(entry(idempotency_key="key-claim"))
    assert isinstance(first, int)
    second = await sink.claim_forwarded(entry(idempotency_key="key-claim"))
    assert second is None
    # blocked or replayed rows do not collide with the partial index
    await sink.record_decision(entry(idempotency_key="key-claim-2", status=BLOCKED))
    claimed_after_block = await sink.claim_forwarded(entry(idempotency_key="key-claim-2"))
    assert isinstance(claimed_after_block, int)
