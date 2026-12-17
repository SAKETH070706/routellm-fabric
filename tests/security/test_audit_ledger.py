"""Deterministic offline unit tests for M5.4a AuditLedgerService.

Note: These tests exercise canonical serialization, SHA-256 hash-chain logic,
sanitization, rollback handling, and simulated advisory-lock concurrency against an
in-memory async session double. Live PostgreSQL 16 concurrency & JSONB round-trip
behavior require a live PostgreSQL instance and are not executed here.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from routellm.db.models import AuditLedgerRecord
from routellm.security import (
    GENESIS_PREV_HASH,
    AuditLedgerService,
    LedgerError,
    LedgerValidationError,
    canonical_json,
    compute_entry_hash,
    normalize_utc_timestamp,
    sanitize_payload,
)


@dataclass
class _StoredRow:
    seq: int
    ts: datetime
    actor: str
    event: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


class _InMemoryLedgerDB:
    """In-memory transactional ledger store simulating PostgreSQL advisory locks."""

    def __init__(self) -> None:
        self.rows: list[_StoredRow] = []
        self.next_seq = 1
        self.advisory_lock = asyncio.Lock()
        self.advisory_lock_calls = 0
        self.fail_on_flush: Exception | None = None
        self.fail_on_commit: Exception | None = None
        self.rollback_count = 0
        self.force_return_order: list[_StoredRow] | None = None

    def session_factory(self) -> Any:
        db = self

        @asynccontextmanager
        async def _ctx() -> Any:
            sess = _FakeAsyncLedgerSession(db)
            try:
                yield sess
            finally:
                if sess._holds_advisory_lock:
                    sess._holds_advisory_lock = False
                    db.advisory_lock.release()

        return _ctx


class _FakeResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def first(self) -> Any:
        return self._items[0] if self._items else None

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return list(self._items)


class _FakeAsyncLedgerSession:
    def __init__(self, db: _InMemoryLedgerDB) -> None:
        self._db = db
        self._staged: list[AuditLedgerRecord] = []
        self._holds_advisory_lock = False
        self.dialect_name = "postgresql"

    def get_bind(self) -> Any:
        return type("_Bind", (), {"dialect": type("_Dial", (), {"name": self.dialect_name})()})()

    def add(self, rec: AuditLedgerRecord) -> None:
        self._staged.append(rec)

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        del params
        sql_text = str(stmt)
        if "pg_advisory_xact_lock" in sql_text:
            self._db.advisory_lock_calls += 1
            if not self._holds_advisory_lock:
                await self._db.advisory_lock.acquire()
                self._holds_advisory_lock = True
            return _FakeResult([])

        rows = (
            list(self._db.force_return_order)
            if self._db.force_return_order is not None
            else list(self._db.rows)
        )
        # Tail query: SELECT seq, hash ORDER BY seq DESC LIMIT 1
        if "audit_ledger.seq, audit_ledger.hash" in sql_text and "DESC" in sql_text:
            if not rows:
                return _FakeResult([])
            tail = max(rows, key=lambda r: r.seq)
            return _FakeResult([(tail.seq, tail.hash)])

        # Verify chain paginated query: WHERE seq > last_seq ORDER BY seq ASC LIMIT batch_size
        if "ORDER BY audit_ledger.seq ASC" in sql_text:
            compiled = stmt.compile()
            params_map = compiled.params
            last_seq = next(
                (v for k, v in params_map.items() if "seq" in k),
                0,
            )
            limit_val = next(
                (v for k, v in params_map.items() if "param" in k and v != last_seq),
                500,
            )
            filtered = [r for r in rows if r.seq > last_seq]
            if self._db.force_return_order is None:
                filtered.sort(key=lambda r: r.seq)
            return _FakeResult(filtered[:limit_val])

        # General query(): optional event/tenant filter, ORDER BY seq DESC LIMIT/OFFSET
        result_rows = sorted(rows, key=lambda r: r.seq, reverse=True)
        for crit in getattr(stmt, "_where_criteria", ()):
            right = getattr(crit, "right", None)
            val = getattr(right, "value", None)
            crit_sql = str(crit)
            if "audit_ledger.event" in crit_sql and isinstance(val, str):
                result_rows = [r for r in result_rows if r.event == val]
            elif "audit_ledger.payload" in crit_sql and isinstance(val, str):
                result_rows = [r for r in result_rows if r.payload.get("tenant_id") == val]
        offset_clause = getattr(stmt, "_offset_clause", None)
        limit_clause = getattr(stmt, "_limit_clause", None)
        offset_val = getattr(offset_clause, "value", 0) or 0
        limit_val = getattr(limit_clause, "value", None)
        sliced = result_rows[offset_val:]
        if limit_val is not None:
            sliced = sliced[:limit_val]
        return _FakeResult(sliced)

    async def flush(self) -> None:
        if self._db.fail_on_flush is not None:
            raise self._db.fail_on_flush
        for rec in self._staged:
            rec.seq = self._db.next_seq
            self._db.next_seq += 1

    async def commit(self) -> None:
        if self._db.fail_on_commit is not None:
            raise self._db.fail_on_commit
        for rec in self._staged:
            self._db.rows.append(
                _StoredRow(
                    seq=int(rec.seq),
                    ts=rec.ts,
                    actor=rec.actor,
                    event=rec.event,
                    payload=dict(rec.payload),
                    prev_hash=rec.prev_hash,
                    hash=rec.hash,
                )
            )
        self._staged.clear()

    async def rollback(self) -> None:
        self._db.rollback_count += 1
        self._staged.clear()


# 1. Canonical JSON determinism
def test_canonical_json_determinism() -> None:
    a = {"b": 2, "a": "héllo", "neg_zero": -0.0, "nested": {"y": True, "x": [1, 2]}}
    b = {"nested": {"x": [1, 2], "y": True}, "a": "héllo", "neg_zero": 0.0, "b": 2}
    out_a = canonical_json(a)
    out_b = canonical_json(b)
    assert out_a == out_b
    assert out_a == '{"a":"héllo","b":2,"neg_zero":0,"nested":{"x":[1,2],"y":true}}'

    uid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    assert canonical_json({"id": uid, "amt": Decimal("1.5")}) == (
        '{"amt":1.5,"id":"11111111-2222-3333-4444-555555555555"}'
    )


# 2. Exact BLUEPRINT §7.5 hash formula against independent test vector
def test_hash_formula_matches_known_vector() -> None:
    ts = datetime(2026, 12, 17, 8, 0, 0, 123456, tzinfo=UTC)
    prev = GENESIS_PREV_HASH
    payload = {"z": 1, "a": "ok"}

    actual = compute_entry_hash(
        prev, ts=ts, actor="admin@test", event="auth.login", payload=payload
    )
    expected_canonical = (
        '{"actor":"admin@test","event":"auth.login",'
        '"payload":{"a":"ok","z":1},"ts":"2026-12-17T08:00:00.123456+00:00"}'
    )
    expected = hashlib.sha256(f"{prev}{expected_canonical}".encode()).hexdigest()
    assert actual == expected


# 3. Successful append + query filtering
@pytest.mark.asyncio
async def test_append_and_query_success() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())

    e1 = await svc.append(
        actor="user:admin",
        event="auth.key_created",
        payload={"key_prefix": "rtk_1234"},
        tenant_id="tenant_a",
    )
    e2 = await svc.append(
        actor="system",
        event="guard.block",
        payload={"reason": "INJECTION"},
        tenant_id="tenant_b",
    )

    assert e1.seq == 1
    assert e1.prev_hash == GENESIS_PREV_HASH
    assert e2.seq == 2
    assert e2.prev_hash == e1.hash
    assert e2.hash != e1.hash

    all_entries = await svc.query()
    assert [e.seq for e in all_entries] == [2, 1]
    assert [e.seq for e in await svc.query(tenant_id="tenant_a")] == [1]
    assert [e.seq for e in await svc.query(event="guard.block")] == [2]


# 4. Empty-chain verification
@pytest.mark.asyncio
async def test_verify_empty_chain() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())

    res = await svc.verify_chain()
    assert res.valid is True
    assert res.count == 0
    assert res.head_hash is None
    assert res.broken_seq is None


# 5. Valid multi-entry chain verification across paginated batches
@pytest.mark.asyncio
async def test_verify_valid_multi_entry_chain_paginated() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())

    last_hash = None
    for idx in range(5):
        entry = await svc.append(
            actor=f"actor_{idx}",
            event="budget.settle",
            payload={"hop": idx + 1},
            tenant_id="tenant_a",
        )
        last_hash = entry.hash

    res = await svc.verify_chain(batch_size=2)
    assert res.valid is True
    assert res.count == 5
    assert res.head_hash == last_hash
    assert res.broken_seq is None


# 6, 7, 8, 9, 10. Tamper detection suite
@pytest.mark.asyncio
async def test_tamper_detection_payload_hash_delete_reorder_prev_hash() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    for idx in range(3):
        await svc.append(actor="admin", event=f"ev_{idx}", payload={"i": idx}, tenant_id="t1")

    # 6. Modified payload
    saved_payload = dict(db.rows[1].payload)
    db.rows[1].payload["i"] = 999
    res_payload = await svc.verify_chain()
    assert res_payload.valid is False
    assert res_payload.broken_seq == 2
    assert res_payload.reason == "hash_mismatch"
    db.rows[1].payload = saved_payload

    # 7. Modified hash
    saved_hash = db.rows[0].hash
    db.rows[0].hash = "a" * 64
    res_hash = await svc.verify_chain()
    assert res_hash.valid is False
    assert res_hash.broken_seq == 1
    assert res_hash.reason == "hash_mismatch"
    db.rows[0].hash = saved_hash

    # 8. Deleted middle entry (seq=2 removed -> seq=3 prev_hash breaks)
    removed = db.rows.pop(1)
    res_deleted = await svc.verify_chain()
    assert res_deleted.valid is False
    assert res_deleted.broken_seq == 3
    assert res_deleted.reason == "prev_hash_mismatch"
    db.rows.insert(1, removed)

    # 9a. Reordered entries returned out of seq order
    db.force_return_order = [db.rows[0], db.rows[2], db.rows[1]]
    res_reordered = await svc.verify_chain()
    assert res_reordered.valid is False
    db.force_return_order = None

    # 9b. Swapped logical contents between seq=1 and seq=2
    db.rows[0].event, db.rows[1].event = db.rows[1].event, db.rows[0].event
    res_swapped = await svc.verify_chain()
    assert res_swapped.valid is False
    assert res_swapped.broken_seq == 1
    db.rows[0].event, db.rows[1].event = db.rows[1].event, db.rows[0].event

    # 10. Invalid genesis prev_hash
    db.rows[0].prev_hash = "f" * 64
    res_prev = await svc.verify_chain()
    assert res_prev.valid is False
    assert res_prev.broken_seq == 1
    assert res_prev.reason == "prev_hash_mismatch"


# 11. Concurrent append behavior under simulated advisory lock
@pytest.mark.asyncio
async def test_concurrent_appends_serialize_cleanly() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())

    entries = await asyncio.gather(
        *(
            svc.append(actor="worker", event="auth.key_used", payload={"n": i}, tenant_id="t1")
            for i in range(6)
        )
    )
    assert db.advisory_lock_calls == 6
    assert len({e.seq for e in entries}) == 6
    assert len({e.hash for e in entries}) == 6

    res = await svc.verify_chain()
    assert res.valid is True
    assert res.count == 6


# 12. Transaction rollback leaves zero partial entries
@pytest.mark.asyncio
async def test_transaction_rollback_leaves_no_partial_entry() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    await svc.append(actor="admin", event="init", payload={"ok": True})

    db.fail_on_flush = RuntimeError("db flush failure")
    with pytest.raises(LedgerError, match="Audit ledger append failed"):
        await svc.append(actor="admin", event="should_rollback", payload={"step": 2})
    db.fail_on_flush = None

    assert db.rollback_count == 1
    assert len(db.rows) == 1

    db.fail_on_commit = RuntimeError("db commit failure")
    with pytest.raises(LedgerError, match="Audit ledger append failed"):
        await svc.append(actor="admin", event="should_rollback_commit", payload={"step": 3})
    db.fail_on_commit = None

    assert db.rollback_count == 2
    assert len(db.rows) == 1
    assert (await svc.verify_chain()).valid is True


# 13. Secret-field sanitization
@pytest.mark.asyncio
async def test_secret_field_and_pattern_sanitization() -> None:
    raw = {
        "api_key": "rtk_" + "1234567890_secretkey",
        "password": "hunter2",
        "password_hash": "$argon2id$v=19$...",
        "refresh_token": ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiIxIn0", "sig123456"]),
        "prompt": "my private prompt",
        "response": "model reply",
        "canary_token": "CANARY_" + "abcdef1234567890",
        "nested": {"user_secret": "topsecret", "detail": "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def"},
        "prompt_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "est_input_tokens": 42,
        "enc_key_id": "k1",
    }
    snapshot = dict(raw)
    cleaned = sanitize_payload(raw)
    assert raw == snapshot  # Does not mutate input dict

    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["password_hash"] == "[REDACTED]"
    assert cleaned["refresh_token"] == "[REDACTED]"
    assert cleaned["prompt"] == "[REDACTED]"
    assert cleaned["response"] == "[REDACTED]"
    assert cleaned["canary_token"] == "[REDACTED]"
    assert cleaned["nested"]["user_secret"] == "[REDACTED]"
    assert "[REDACTED]" in cleaned["nested"]["detail"]
    # Safe metadata fields preserved
    assert cleaned["prompt_sha256"] == raw["prompt_sha256"]
    assert cleaned["est_input_tokens"] == 42
    assert cleaned["enc_key_id"] == "k1"

    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    entry = await svc.append(actor="gateway", event="auth.login", payload=raw, tenant_id="t1")
    serialized = json.dumps(entry.payload)
    assert "hunter2" not in serialized
    assert "rtk_1234567890_secretkey" not in serialized
    assert "CANARY_abcdef1234567890" not in serialized


# 14. Invalid JSON values & parameter validation
@pytest.mark.asyncio
async def test_invalid_json_and_parameter_validation() -> None:
    for bad_obj in (
        {"x": float("nan")},
        {"x": float("inf")},
        {"x": float("-inf")},
        {"x": Decimal("NaN")},
        {1: "non_string_key"},
        {"obj": object()},
    ):
        with pytest.raises(LedgerValidationError):
            canonical_json(bad_obj)

    with pytest.raises(LedgerValidationError):
        compute_entry_hash("bad_hash", ts=datetime.now(UTC), actor="a", event="e", payload={})

    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    with pytest.raises(LedgerValidationError):
        await svc.append(actor="   ", event="e", payload={})
    with pytest.raises(LedgerValidationError):
        await svc.append(actor="a", event="", payload={})
    with pytest.raises(LedgerValidationError):
        await svc.verify_chain(batch_size=0)
    with pytest.raises(LedgerValidationError):
        await svc.query(limit=0)
    with pytest.raises(LedgerValidationError):
        await svc.query(offset=-1)


# 15. Timestamp normalization and timezone round-trip verification consistency
@pytest.mark.asyncio
async def test_timestamp_normalization_and_verification_consistency() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    ts_utc = datetime(2026, 12, 17, 6, 30, 0, 987654, tzinfo=UTC)
    ts_ist = ts_utc.astimezone(ist)
    ts_naive = ts_utc.replace(tzinfo=None)

    assert normalize_utc_timestamp(ts_ist) == ts_utc
    assert normalize_utc_timestamp(ts_naive) == ts_utc

    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    entry = await svc.append(actor="admin", event="config.reload", payload={"v": 3}, ts=ts_utc)
    # Simulate PostgreSQL driver returning timestamptz in non-UTC offset
    db.rows[0].ts = ts_ist
    assert entry.hash == compute_entry_hash(
        GENESIS_PREV_HASH, ts=ts_ist, actor="admin", event="config.reload", payload={"v": 3}
    )
    res = await svc.verify_chain()
    assert res.valid is True
    assert res.count == 1


# 16. JSONB numeric canonicalization & round-trip consistency regressions
@pytest.mark.asyncio
async def test_jsonb_numeric_canonicalization_and_round_trip() -> None:
    assert canonical_json({"x": 1e20}) == canonical_json({"x": 100000000000000000000})
    assert canonical_json({"x": 1.0}) == canonical_json({"x": 1})
    assert canonical_json({"x": Decimal("1.50")}) == canonical_json({"x": 1.5})
    assert canonical_json({"x": -0.0}) == canonical_json({"x": 0})
    assert canonical_json({"x": 1e-7}) == canonical_json({"x": Decimal("0.0000001")})
    assert canonical_json({"x": 1e-12}) == '{"x":1e-12}'

    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())
    entry = await svc.append(
        actor="bench",
        event="budget.calc",
        payload={
            "large": 1e20,
            "int_float": 2.0,
            "dec": Decimal("3.2500"),
            "neg_zero": -0.0,
            "tiny": 1e-12,
        },
    )
    # Simulate PostgreSQL JSONB returning large scientific floats as int & stripping trailing zeros
    db.rows[0].payload = {
        "large": 100000000000000000000,
        "int_float": 2,
        "dec": 3.25,
        "neg_zero": 0,
        "tiny": 0.000000000001,
    }
    res = await svc.verify_chain()
    assert res.valid is True
    assert res.head_hash == entry.hash


# 17. Strengthened key-token sanitization & embedded credential patterns
def test_strengthened_payload_sanitization_nested_and_credentials() -> None:
    pem_key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
    raw = {
        "secret_value": "s1",
        "authorization_header": "Basic dXNlcjpwYXNz",
        "api_key_plaintext": "raw-api-key",
        "my_secret_tokens": "bypass-attempt",
        "db_url": "postgresql://admin:supersecret@db.internal:5432/prod",
        "nested_list": [
            {"pem": pem_key, "credential_id": "cred-1"},
            "Bearer eyJhbGciOiJIUzI1NiJ9.payload123.sig123456",
        ],
        "prompt_sha256": "abc123",
    }
    cleaned = sanitize_payload(raw)
    assert cleaned["secret_value"] == "[REDACTED]"
    assert cleaned["authorization_header"] == "[REDACTED]"
    assert cleaned["api_key_plaintext"] == "[REDACTED]"
    assert cleaned["my_secret_tokens"] == "[REDACTED]"
    assert "supersecret" not in cleaned["db_url"]
    assert "[REDACTED]@" in cleaned["db_url"]
    assert "PRIVATE KEY" not in cleaned["nested_list"][0]["pem"]
    assert cleaned["nested_list"][0]["credential_id"] == "[REDACTED]"
    assert "[REDACTED]" in cleaned["nested_list"][1]
    assert cleaned["prompt_sha256"] == "abc123"


# 18. Caller-owned session never commits or rolls back
@pytest.mark.asyncio
async def test_append_caller_owned_session_never_commits_or_rollbacks() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(session_factory=None, use_advisory_lock=True)

    class _CallerSession(_FakeAsyncLedgerSession):
        def __init__(self) -> None:
            super().__init__(db)
            self.flushed = False

        async def flush(self) -> None:
            self.flushed = True
            await super().flush()

        async def commit(self) -> None:
            raise AssertionError("AuditLedgerService must not commit caller-owned session")

        async def rollback(self) -> None:
            raise AssertionError("AuditLedgerService must not rollback caller-owned session")

    caller_sess = _CallerSession()
    entry = await svc.append(
        actor="orchestrator",
        event="request.ok",
        payload={"ok": True},
        session=caller_sess,  # type: ignore[arg-type]
    )
    assert caller_sess.flushed is True
    assert db.advisory_lock_calls == 1
    assert entry.seq == 1

    # Flush error propagates without calling commit() or rollback() on caller_sess
    db.fail_on_flush = RuntimeError("flush boom")
    with pytest.raises(LedgerError, match="Audit ledger append failed"):
        await svc.append(
            actor="orchestrator",
            event="request.fail",
            payload={"ok": False},
            session=caller_sess,  # type: ignore[arg-type]
        )
    db.fail_on_flush = None


# 19. Query pagination, filtering, and invalid pagination args
@pytest.mark.asyncio
async def test_query_pagination_filtering_and_invalid_args() -> None:
    db = _InMemoryLedgerDB()
    svc = AuditLedgerService(db.session_factory())

    for i in range(1, 7):
        await svc.append(
            actor="admin",
            event="ev_a" if i % 2 == 1 else "ev_b",
            payload={"idx": i},
            tenant_id="t1" if i <= 4 else "t2",
        )

    page1 = await svc.query(limit=2, offset=0)
    page2 = await svc.query(limit=2, offset=2)
    page3 = await svc.query(limit=2, offset=4)
    assert [e.seq for e in page1] == [6, 5]
    assert [e.seq for e in page2] == [4, 3]
    assert [e.seq for e in page3] == [2, 1]

    filtered = await svc.query(tenant_id="t1", event="ev_b", limit=1, offset=1)
    assert [e.seq for e in filtered] == [2]

    for bad_limit in (True, 0, 501):
        with pytest.raises(LedgerValidationError):
            await svc.query(limit=bad_limit)  # type: ignore[arg-type]
    for bad_offset in (True, -1):
        with pytest.raises(LedgerValidationError):
            await svc.query(offset=bad_offset)  # type: ignore[arg-type]
