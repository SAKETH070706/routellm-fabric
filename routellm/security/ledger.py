"""M5.4a Tamper-evident append-only SHA-256 audit ledger (BLUEPRINT §7.5, I6, I7)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import re
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from prometheus_client import Counter
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from routellm.db.models import AuditLedgerRecord
from routellm.security.redaction import (
    sanitize_value as _shared_sanitize_value,
)

logger = logging.getLogger("routellm.security.ledger")

GENESIS_PREV_HASH = "0" * 64
LEDGER_ADVISORY_LOCK_ID = 7265847683
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

AUDIT_LEDGER_EVENTS = Counter(
    "routellm_security_ledger_events_total",
    "Total audit ledger operations by outcome",
    ["operation", "outcome"],
)
AUDIT_LEDGER_ERRORS = Counter(
    "routellm_security_ledger_errors_total",
    "Total audit ledger errors",
    ["operation"],
)


class LedgerError(RuntimeError):
    """Raised when an audit ledger persistence or verification operation fails."""


class LedgerValidationError(LedgerError, ValueError):
    """Raised when audit ledger inputs or payload values fail validation."""


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Verified or appended audit ledger entry."""

    seq: int
    ts: datetime
    actor: str
    event: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


@dataclass(frozen=True, slots=True)
class LedgerVerifyResult:
    """Result of verifying the audit ledger SHA-256 hash chain."""

    valid: bool
    count: int
    head_hash: str | None
    broken_seq: int | None = None
    reason: str | None = None


def normalize_utc_timestamp(ts: datetime | None = None) -> datetime:
    """Normalize timestamp to UTC with microsecond precision matching PostgreSQL timestamptz."""
    if ts is None:
        return datetime.now(UTC)
    if not isinstance(ts, datetime):
        raise LedgerValidationError("ts must be a datetime instance")
    if ts.tzinfo is None:
        return ts.replace(tzinfo=UTC)
    return ts.astimezone(UTC)


def _canonical_decimal(val: int | float | Decimal) -> Decimal:
    """Convert finite int, float, or Decimal into a normalized Decimal for JSONB consistency."""
    if isinstance(val, int):
        d = Decimal(val)
    elif isinstance(val, float):
        if not math.isfinite(val):
            raise LedgerValidationError("Non-finite float values (NaN/Infinity) are forbidden")
        d = Decimal("0") if val == 0.0 else Decimal(str(val))
    elif isinstance(val, Decimal):
        if not val.is_finite():
            raise LedgerValidationError("Non-finite Decimal values are forbidden")
        d = val
    else:
        raise LedgerValidationError(f"Unsupported numeric type: {type(val).__name__}")
    norm = d.normalize()
    return Decimal("0") if norm == 0 else norm


def _format_canonical_number(val: int | float | Decimal) -> str:
    """Format numeric values identically across int, float, and PostgreSQL JSONB numeric."""
    d = _canonical_decimal(val)
    if d == 0:
        return "0"
    adj = d.adjusted()
    if -6 <= adj <= 15:
        rendered = format(d, "f")
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return rendered or "0"
    return str(d).lower()


def _normalize_storage_value(val: Any) -> Any:
    """Normalize payload values into JSONB-compatible Python types without losing numbers."""
    if val is None or isinstance(val, (bool, str, int)):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            raise LedgerValidationError("Non-finite float values (NaN/Infinity) are forbidden")
        return 0.0 if val == 0.0 else val
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise LedgerValidationError("Non-finite Decimal values are forbidden")
        if val == val.to_integral_value():
            return int(val)
        f_val = float(val)
        if not math.isfinite(f_val):
            raise LedgerValidationError("Decimal value out of finite float range")
        return 0.0 if f_val == 0.0 else f_val
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, datetime):
        return normalize_utc_timestamp(val).isoformat(timespec="microseconds")
    if isinstance(val, (list, tuple)):
        return [_normalize_storage_value(item) for item in val]
    if isinstance(val, Mapping):
        out: dict[str, Any] = {}
        for k, v in val.items():
            if not isinstance(k, str):
                raise LedgerValidationError("JSON object keys must be strings")
            out[k] = _normalize_storage_value(v)
        return out
    raise LedgerValidationError(f"Unsupported JSON payload value type: {type(val).__name__}")


def _encode_canonical_value(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float, Decimal)):
        return _format_canonical_number(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False, allow_nan=False)
    if isinstance(val, uuid.UUID):
        return json.dumps(str(val), ensure_ascii=False)
    if isinstance(val, datetime):
        return json.dumps(
            normalize_utc_timestamp(val).isoformat(timespec="microseconds"),
            ensure_ascii=False,
        )
    if isinstance(val, (list, tuple)):
        return "[" + ",".join(_encode_canonical_value(item) for item in val) + "]"
    if isinstance(val, Mapping):
        items: list[str] = []
        for k in sorted(val.keys()):
            if not isinstance(k, str):
                raise LedgerValidationError("JSON object keys must be strings")
            k_json = json.dumps(k, ensure_ascii=False, allow_nan=False)
            v_json = _encode_canonical_value(val[k])
            items.append(f"{k_json}:{v_json}")
        return "{" + ",".join(items) + "}"
    raise LedgerValidationError(f"Unsupported JSON payload value type: {type(val).__name__}")


def canonical_json(obj: Any) -> str:
    """Serialize obj deterministically as compact UTF-8 JSON (JSONB-round-trip safe)."""
    return _encode_canonical_value(obj)


def _sanitize_value(val: Any) -> Any:
    return _shared_sanitize_value(
        val,
        preserve_tuples=False,
        non_str_key_error=LedgerValidationError,
    )


def sanitize_payload(payload: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return a deep-sanitized, JSON-validated copy of an audit event payload."""
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise LedgerValidationError("payload must be a mapping")
    sanitized = _sanitize_value(payload)
    normalized = _normalize_storage_value(sanitized)
    if not isinstance(normalized, dict):
        raise LedgerValidationError("payload must normalize to a JSON object")
    return normalized


def _validate_non_empty_str(val: Any, *, field_name: str) -> str:
    if not isinstance(val, str) or not val.strip():
        raise LedgerValidationError(f"{field_name} must be a non-empty string")
    return val


def compute_entry_hash(
    prev_hash: str,
    *,
    ts: datetime,
    actor: str,
    event: str,
    payload: Mapping[str, Any],
) -> str:
    """Compute SHA-256(prev_hash + canonical_json(event_envelope)) per BLUEPRINT §7.5."""
    if not isinstance(prev_hash, str) or not _SHA256_HEX_RE.match(prev_hash):
        raise LedgerValidationError("prev_hash must be a 64-character lowercase hex SHA-256 string")
    _validate_non_empty_str(actor, field_name="actor")
    _validate_non_empty_str(event, field_name="event")
    ts_utc = normalize_utc_timestamp(ts)
    envelope = {
        "actor": actor,
        "event": event,
        "payload": dict(payload),
        "ts": ts_utc.isoformat(timespec="microseconds"),
    }
    raw = f"{prev_hash}{canonical_json(envelope)}".encode()
    return hashlib.sha256(raw).hexdigest()


class AuditLedgerService:
    """Append-only SHA-256 hash-chain audit ledger backed by SQLAlchemy AsyncSession.

    Integrity limitation:
    - Recomputing the chain detects modified rows, invalid `prev_hash` links, out-of-order
      sequences, and deleted middle/first entries. Deleting the final (tail) entry or
      truncating the table cannot be detected from `audit_ledger` alone without a DB-level
      `BEFORE UPDATE OR DELETE` trigger and an externally stored head-hash/seq checkpoint.
    """

    def __init__(
        self,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
        *,
        advisory_lock_id: int = LEDGER_ADVISORY_LOCK_ID,
        use_advisory_lock: bool | None = None,
        db_timeout_s: float = 5.0,
    ) -> None:
        if isinstance(advisory_lock_id, bool) or not isinstance(advisory_lock_id, int):
            raise ValueError("advisory_lock_id must be an integer")
        if (
            isinstance(db_timeout_s, bool)
            or not isinstance(db_timeout_s, (int, float))
            or not math.isfinite(float(db_timeout_s))
            or float(db_timeout_s) <= 0.0
        ):
            raise ValueError("db_timeout_s must be a finite positive number")

        self._session_factory = session_factory
        self._lock_id = advisory_lock_id
        self._use_advisory_lock = use_advisory_lock
        self._db_timeout_s = float(db_timeout_s)

    def _should_acquire_advisory_lock(self, session: AsyncSession) -> bool:
        if self._use_advisory_lock is not None:
            return self._use_advisory_lock
        try:
            bind = session.get_bind()
            dialect = getattr(bind, "dialect", None)
            return getattr(dialect, "name", None) == "postgresql"
        except Exception:
            return False

    async def _append_in_session(
        self,
        sess: AsyncSession,
        *,
        actor: str,
        event: str,
        payload: dict[str, Any],
        ts_utc: datetime,
    ) -> AuditEntry:
        if self._should_acquire_advisory_lock(sess):
            await sess.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": self._lock_id},
            )

        tail_stmt = (
            select(AuditLedgerRecord.seq, AuditLedgerRecord.hash)
            .order_by(AuditLedgerRecord.seq.desc())
            .limit(1)
        )
        tail_row = (await sess.execute(tail_stmt)).first()
        prev_hash = GENESIS_PREV_HASH if tail_row is None else str(tail_row[1])

        entry_hash = compute_entry_hash(
            prev_hash,
            ts=ts_utc,
            actor=actor,
            event=event,
            payload=payload,
        )
        record = AuditLedgerRecord(
            ts=ts_utc,
            actor=actor,
            event=event,
            payload=payload,
            prev_hash=prev_hash,
            hash=entry_hash,
        )
        sess.add(record)
        await sess.flush()
        seq_val = int(record.seq) if record.seq is not None else 0
        return AuditEntry(
            seq=seq_val,
            ts=ts_utc,
            actor=actor,
            event=event,
            payload=payload,
            prev_hash=prev_hash,
            hash=entry_hash,
        )

    async def append(
        self,
        *,
        actor: str,
        event: str,
        payload: Mapping[str, Any] | None = None,
        tenant_id: str | None = None,
        ts: datetime | None = None,
        session: AsyncSession | None = None,
    ) -> AuditEntry:
        """Append a sanitized event to the hash chain inside a single serialized transaction."""
        _validate_non_empty_str(actor, field_name="actor")
        _validate_non_empty_str(event, field_name="event")
        ts_utc = normalize_utc_timestamp(ts)
        clean_payload = sanitize_payload(payload)
        if tenant_id is not None:
            _validate_non_empty_str(tenant_id, field_name="tenant_id")
            clean_payload.setdefault("tenant_id", tenant_id)

        if session is not None:
            try:
                entry = await asyncio.wait_for(
                    self._append_in_session(
                        session,
                        actor=actor,
                        event=event,
                        payload=clean_payload,
                        ts_utc=ts_utc,
                    ),
                    timeout=self._db_timeout_s,
                )
            except LedgerError:
                AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
                raise
            except TimeoutError as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
                raise LedgerError("Audit ledger append timed out") from exc
            except Exception as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
                logger.warning("Audit ledger append failed event=%s", event)
                raise LedgerError("Audit ledger append failed") from exc

            AUDIT_LEDGER_EVENTS.labels(operation="append", outcome="ok").inc()
            return entry

        if self._session_factory is None:
            AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
            raise LedgerError("No database session_factory configured for audit ledger")

        session_factory = self._session_factory

        async def _run_tx() -> AuditEntry:
            async with session_factory() as sess:
                try:
                    entry = await self._append_in_session(
                        sess,
                        actor=actor,
                        event=event,
                        payload=clean_payload,
                        ts_utc=ts_utc,
                    )
                    await sess.commit()
                    return entry
                except Exception:
                    await sess.rollback()
                    raise

        try:
            entry = await asyncio.wait_for(_run_tx(), timeout=self._db_timeout_s)
        except LedgerError:
            AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
            raise
        except TimeoutError as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
            raise LedgerError("Audit ledger append timed out") from exc
        except Exception as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="append").inc()
            logger.warning("Audit ledger transaction failed event=%s", event)
            raise LedgerError("Audit ledger append failed") from exc

        AUDIT_LEDGER_EVENTS.labels(operation="append", outcome="ok").inc()
        return entry

    async def _verify_in_session(
        self, sess: AsyncSession, *, batch_size: int
    ) -> LedgerVerifyResult:
        last_seq = 0
        count = 0
        expected_prev = GENESIS_PREV_HASH
        head_hash: str | None = None

        while True:
            stmt = (
                select(AuditLedgerRecord)
                .where(AuditLedgerRecord.seq > last_seq)
                .order_by(AuditLedgerRecord.seq.asc())
                .limit(batch_size)
            )
            rows = list((await sess.execute(stmt)).scalars().all())
            if not rows:
                break

            for row in rows:
                row_seq = int(row.seq)
                if count > 0 and row_seq <= last_seq:
                    AUDIT_LEDGER_EVENTS.labels(operation="verify", outcome="tampered").inc()
                    return LedgerVerifyResult(
                        valid=False,
                        count=count,
                        head_hash=head_hash,
                        broken_seq=row_seq,
                        reason="sequence_order_violation",
                    )

                if not isinstance(row.prev_hash, str) or not hmac.compare_digest(
                    row.prev_hash, expected_prev
                ):
                    AUDIT_LEDGER_EVENTS.labels(operation="verify", outcome="tampered").inc()
                    return LedgerVerifyResult(
                        valid=False,
                        count=count,
                        head_hash=head_hash,
                        broken_seq=row_seq,
                        reason="prev_hash_mismatch",
                    )

                try:
                    expected_hash = compute_entry_hash(
                        row.prev_hash,
                        ts=row.ts,
                        actor=row.actor,
                        event=row.event,
                        payload=row.payload,
                    )
                except LedgerValidationError:
                    AUDIT_LEDGER_EVENTS.labels(operation="verify", outcome="tampered").inc()
                    return LedgerVerifyResult(
                        valid=False,
                        count=count,
                        head_hash=head_hash,
                        broken_seq=row_seq,
                        reason="invalid_entry_data",
                    )

                if not isinstance(row.hash, str) or not hmac.compare_digest(
                    row.hash, expected_hash
                ):
                    AUDIT_LEDGER_EVENTS.labels(operation="verify", outcome="tampered").inc()
                    return LedgerVerifyResult(
                        valid=False,
                        count=count,
                        head_hash=head_hash,
                        broken_seq=row_seq,
                        reason="hash_mismatch",
                    )

                expected_prev = row.hash
                head_hash = row.hash
                last_seq = row_seq
                count += 1

            if len(rows) < batch_size:
                break

        AUDIT_LEDGER_EVENTS.labels(operation="verify", outcome="valid").inc()
        return LedgerVerifyResult(
            valid=True,
            count=count,
            head_hash=head_hash,
            broken_seq=None,
            reason=None,
        )

    async def verify_chain(
        self, *, batch_size: int = 500, session: AsyncSession | None = None
    ) -> LedgerVerifyResult:
        """Recompute and verify every SHA-256 link in the audit ledger."""
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise LedgerValidationError("batch_size must be a positive integer")

        if session is not None:
            try:
                return await asyncio.wait_for(
                    self._verify_in_session(session, batch_size=batch_size),
                    timeout=self._db_timeout_s,
                )
            except TimeoutError as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
                raise LedgerError("Audit ledger verify timed out") from exc
            except LedgerError:
                AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
                raise
            except Exception as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
                raise LedgerError("Audit ledger verify failed") from exc

        if self._session_factory is None:
            AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
            raise LedgerError("No database session_factory configured for audit ledger")

        session_factory = self._session_factory

        async def _run_verify() -> LedgerVerifyResult:
            async with session_factory() as sess:
                return await self._verify_in_session(sess, batch_size=batch_size)

        try:
            return await asyncio.wait_for(_run_verify(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
            raise LedgerError("Audit ledger verify timed out") from exc
        except LedgerError:
            AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
            raise
        except Exception as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="verify").inc()
            raise LedgerError("Audit ledger verify failed") from exc

    async def query(
        self,
        *,
        tenant_id: str | None = None,
        event: str | None = None,
        limit: int = 50,
        offset: int = 0,
        session: AsyncSession | None = None,
    ) -> list[AuditEntry]:
        """Query recent audit ledger entries ordered newest-first, optionally tenant-filtered."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise LedgerValidationError("limit must be an integer between 1 and 500")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise LedgerValidationError("offset must be a non-negative integer")
        if tenant_id is not None:
            _validate_non_empty_str(tenant_id, field_name="tenant_id")
        if event is not None:
            _validate_non_empty_str(event, field_name="event")

        async def _run_query(sess: AsyncSession) -> list[AuditEntry]:
            stmt = select(AuditLedgerRecord)
            if event is not None:
                stmt = stmt.where(AuditLedgerRecord.event == event)
            if tenant_id is not None:
                stmt = stmt.where(AuditLedgerRecord.payload["tenant_id"].astext == tenant_id)
            stmt = stmt.order_by(AuditLedgerRecord.seq.desc()).limit(limit).offset(offset)
            rows = list((await sess.execute(stmt)).scalars().all())
            return [
                AuditEntry(
                    seq=int(r.seq),
                    ts=normalize_utc_timestamp(r.ts),
                    actor=str(r.actor),
                    event=str(r.event),
                    payload=dict(r.payload) if isinstance(r.payload, Mapping) else {},
                    prev_hash=str(r.prev_hash),
                    hash=str(r.hash),
                )
                for r in rows
            ]

        if session is not None:
            try:
                return await asyncio.wait_for(_run_query(session), timeout=self._db_timeout_s)
            except TimeoutError as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="query").inc()
                raise LedgerError("Audit ledger query timed out") from exc
            except Exception as exc:
                AUDIT_LEDGER_ERRORS.labels(operation="query").inc()
                raise LedgerError("Audit ledger query failed") from exc

        if self._session_factory is None:
            AUDIT_LEDGER_ERRORS.labels(operation="query").inc()
            raise LedgerError("No database session_factory configured for audit ledger")

        session_factory = self._session_factory

        async def _open_and_query() -> list[AuditEntry]:
            async with session_factory() as sess:
                return await _run_query(sess)

        try:
            return await asyncio.wait_for(_open_and_query(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="query").inc()
            raise LedgerError("Audit ledger query timed out") from exc
        except Exception as exc:
            AUDIT_LEDGER_ERRORS.labels(operation="query").inc()
            raise LedgerError("Audit ledger query failed") from exc


__all__ = [
    "AUDIT_LEDGER_ERRORS",
    "AUDIT_LEDGER_EVENTS",
    "AuditEntry",
    "AuditLedgerService",
    "GENESIS_PREV_HASH",
    "LEDGER_ADVISORY_LOCK_ID",
    "LedgerError",
    "LedgerValidationError",
    "LedgerVerifyResult",
    "canonical_json",
    "compute_entry_hash",
    "normalize_utc_timestamp",
    "sanitize_payload",
]
