"""Gated live PostgreSQL 16 integration tests for M5 security components (requires DATABASE_URL)."""

from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from routellm.db.models import ApiKey, AuditLedgerRecord, Tenant, User
from routellm.security.auth import (
    ApiKeyService,
    AuthenticationError,
    PasswordHasher,
)
from routellm.security.guard import RedisPostgresTenantLoader, TenantNotFoundError
from routellm.security.ledger import AuditLedgerService

DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="DATABASE_URL not set")


@asynccontextmanager
async def _pg_session_factory() -> Any:
    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_postgres_audit_ledger_concurrent_append_jsonb_and_immutability() -> None:
    tenant_id = f"pg_led_{uuid.uuid4().hex[:8]}"
    async with _pg_session_factory() as factory:
        svc = AuditLedgerService(factory)

        # Verify empty tenant query returns []
        empty_rows = await svc.query(tenant_id=tenant_id)
        assert empty_rows == []

        # Concurrent appends exercise PostgreSQL pg_advisory_xact_lock serialization
        # and real JSONB numeric round-trip (1e20, Decimal, -0.0).
        async def _append(idx: int) -> Any:
            return await svc.append(
                actor="pg-integration",
                event=f"evt.{idx}",
                tenant_id=tenant_id,
                payload={
                    "idx": idx,
                    "large_sci": 1e20,
                    "decimal_val": Decimal("0.012500"),
                    "neg_zero": -0.0,
                    "api_key": "rlf_" + "secretvalue123456",
                },
            )

        entries = await asyncio.gather(*[_append(i) for i in range(6)])
        seqs = sorted(e.seq for e in entries)
        assert len(set(seqs)) == 6

        queried = await svc.query(tenant_id=tenant_id, limit=50)
        assert len(queried) == 6
        assert all("secretvalue123456" not in str(row.payload) for row in queried)

        # Full chain verification against PostgreSQL JSONB-stored entries
        report = await svc.verify_chain()
        assert report.valid is True
        assert report.count >= 6

        # Database-level immutability trigger from migration 0002 must reject UPDATE and DELETE
        async with factory() as session:
            with pytest.raises(DBAPIError):
                await session.execute(
                    text("UPDATE audit_ledger SET event = 'tampered' WHERE seq = :s"),
                    {"s": seqs[0]},
                )
            await session.rollback()

            with pytest.raises(DBAPIError):
                await session.execute(
                    text("DELETE FROM audit_ledger WHERE seq = :s"),
                    {"s": seqs[0]},
                )
            await session.rollback()


@pytest.mark.asyncio
async def test_postgres_api_key_lifecycle_isolation_and_revocation() -> None:
    t1 = f"pg_t1_{uuid.uuid4().hex[:8]}"
    t2 = f"pg_t2_{uuid.uuid4().hex[:8]}"
    async with _pg_session_factory() as factory:
        async with factory() as session:
            session.add_all(
                [
                    Tenant(id=t1, name="Tenant One"),
                    Tenant(id=t2, name="Tenant Two"),
                ]
            )
            await session.commit()

        svc = ApiKeyService(factory)
        try:
            created1 = await svc.create_key(tenant_id=t1, role="client")
            created2 = await svc.create_key(tenant_id=t2, role="admin")

            # Verify plaintext raw key is never persisted in PostgreSQL
            async with factory() as session:
                row = (
                    await session.execute(select(ApiKey).where(ApiKey.id == created1.id))
                ).scalar_one()
                assert row.key_hash != created1.raw_key
                assert created1.raw_key not in row.prefix
                assert row.last_used_at is None

            # Authenticate updates last_used_at and returns authoritative tenant & role
            auth1 = await svc.authenticate_key(created1.raw_key)
            assert auth1.tenant_id == t1
            assert auth1.role == "client"

            auth2 = await svc.authenticate_key(created2.raw_key)
            assert auth2.tenant_id == t2
            assert auth2.role == "admin"

            async with factory() as session:
                row_after = (
                    await session.execute(select(ApiKey).where(ApiKey.id == created1.id))
                ).scalar_one()
                assert row_after.last_used_at is not None

            # Revoke key1 -> immediate authentication failure; key2 unaffected
            assert await svc.revoke_key(created1.id) is True
            with pytest.raises(AuthenticationError):
                await svc.authenticate_key(created1.raw_key)
            assert (await svc.authenticate_key(created2.raw_key)).tenant_id == t2
        finally:
            async with factory() as session:
                await session.execute(delete(ApiKey).where(ApiKey.tenant_id.in_([t1, t2])))
                await session.execute(delete(Tenant).where(Tenant.id.in_([t1, t2])))
                await session.commit()


@pytest.mark.asyncio
async def test_postgres_admin_user_password_hash_and_tx_rollback() -> None:
    tenant_id = f"pg_adm_{uuid.uuid4().hex[:8]}"
    email = f"admin_{uuid.uuid4().hex[:8]}@routellm.test"
    hasher = PasswordHasher()

    async with _pg_session_factory() as factory:
        async with factory() as session:
            session.add(Tenant(id=tenant_id, name="Admin Tenant"))
            session.add(
                User(
                    email=email,
                    password_hash=hasher.hash_password("CorrectHorseBattery!99"),
                    role="admin",
                    tenant_id=tenant_id,
                )
            )
            await session.commit()

        key_svc = ApiKeyService(factory)
        ledger_svc = AuditLedgerService(factory)

        try:
            async with factory() as session:
                user = (
                    await session.execute(select(User).where(User.email == email))
                ).scalar_one()
                assert hasher.verify_password(user.password_hash, "CorrectHorseBattery!99")
                assert not hasher.verify_password(user.password_hash, "WrongPassword")
                assert user.tenant_id == tenant_id

            # Atomic shared-session transaction: rollback removes BOTH ApiKey and AuditLedgerRecord
            with pytest.raises(RuntimeError, match="forced rollback"):
                async with factory() as session:
                    async with session.begin():
                        created = await key_svc.create_key(
                            tenant_id=tenant_id, role="client", session=session
                        )
                        await ledger_svc.append(
                            actor=email,
                            event="key.created.rollback_test",
                            tenant_id=tenant_id,
                            payload={"key_id": str(created.id)},
                            session=session,
                        )
                        raise RuntimeError("forced rollback")

            async with factory() as session:
                keys = (
                    await session.execute(select(ApiKey).where(ApiKey.tenant_id == tenant_id))
                ).scalars().all()
                led_rows = (
                    await session.execute(
                        select(AuditLedgerRecord).where(
                            AuditLedgerRecord.tenant_id == tenant_id,
                            AuditLedgerRecord.event == "key.created.rollback_test",
                        )
                    )
                ).scalars().all()
                assert keys == []
                assert led_rows == []
        finally:
            async with factory() as session:
                await session.execute(delete(ApiKey).where(ApiKey.tenant_id == tenant_id))
                await session.execute(delete(User).where(User.email == email))
                await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await session.commit()


@pytest.mark.asyncio
async def test_postgres_tenant_loader_policies_and_missing_tenant() -> None:
    tenant_id = f"pg_tl_{uuid.uuid4().hex[:8]}"
    async with _pg_session_factory() as factory:
        async with factory() as session:
            session.add(
                Tenant(
                    id=tenant_id,
                    name="Policy Tenant",
                    daily_budget_usd=Decimal("12.500000"),
                    per_request_cap_usd=Decimal("0.350000"),
                    privacy_policy="local_only",
                    premium_share_cap=Decimal("0.200"),
                )
            )
            await session.commit()

        try:
            loader = RedisPostgresTenantLoader(factory, redis_client=None)
            state = await loader.load(tenant_id)
            assert state.tenant_id == tenant_id
            assert state.per_request_cap_usd == 0.35
            assert state.privacy_policy == "local_only"
            # Without Redis, live balance fails closed to 0.0
            assert state.remaining_usd == 0.0

            limits = await loader.load_limits(tenant_id)
            assert limits.daily_budget_usd == 12.5
            assert limits.per_request_cap_usd == 0.35

            with pytest.raises(TenantNotFoundError):
                await loader.load(f"missing_{uuid.uuid4().hex[:8]}")
        finally:
            async with factory() as session:
                await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await session.commit()
