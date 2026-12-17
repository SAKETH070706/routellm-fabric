"""Gated combined Redis 7 + PostgreSQL 16 integration tests (requires REDIS_URL & DATABASE_URL)."""

from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import jwt
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from routellm.db.models import ApiKey, ModelCallRecord, RequestRecord, Tenant, User
from routellm.security.auth import (
    ApiKeyService,
    JWTConfig,
    JWTService,
    PasswordHasher,
    RefreshTokenStore,
)
from routellm.security.budget import (
    _TENANTS_ZSET_KEY,
    BudgetLimits,
    RedisBudgetGuard,
    _ScopeKeys,
    format_utc_day,
)
from routellm.security.guard import RedisPostgresTenantLoader
from routellm.security.ledger import AuditLedgerService

REDIS_URL = os.environ.get("REDIS_URL", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not (REDIS_URL and DATABASE_URL),
    reason="REDIS_URL and DATABASE_URL required",
)


async def _cleanup_redis_namespace(client: Any, *tokens: str) -> None:
    """Delete only Redis keys matching the test's unique UUID tokens (never FLUSHDB)."""
    for tok in tokens:
        keys = [k async for k in client.scan_iter(match=f"*{tok}*")]
        if keys:
            await client.delete(*keys)
        await client.srem("budget:tenants", tok)
        await client.zrem(_TENANTS_ZSET_KEY, tok)


@asynccontextmanager
async def _pg_session_factory() -> Any:
    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_redis_postgres_tenant_loader_cache_invalidation_and_live_balance() -> None:
    import redis.asyncio as aioredis

    redis_client = aioredis.from_url(REDIS_URL)
    tenant_id = f"rp_tl_{uuid.uuid4().hex[:8]}"

    async with _pg_session_factory() as factory:
        async with factory() as session:
            session.add(
                Tenant(
                    id=tenant_id,
                    name="Combined Tenant",
                    daily_budget_usd=Decimal("10.000000"),
                    per_request_cap_usd=Decimal("0.500000"),
                    privacy_policy="redact_then_external",
                )
            )
            await session.commit()

        loader = RedisPostgresTenantLoader(factory, redis_client)
        budget = RedisBudgetGuard(redis_client)
        limits = BudgetLimits(daily_budget_usd=10.0, per_request_cap_usd=0.50)

        try:
            # First load hits PG, backfills Redis cache via _LUA_BACKFILL_TENANT_CACHE
            s1 = await loader.load(tenant_id)
            assert s1.remaining_usd == 10.0
            cached = await redis_client.get(RedisPostgresTenantLoader.cache_key(tenant_id))
            assert cached is not None

            # Reserve $0.40 in Redis -> live balance via _LUA_READ_LIVE_BALANCE reflects $9.60
            assert await budget.reserve(tenant_id, "req_rp_1", 1, 0.40, limits=limits) is True
            s2 = await loader.load(tenant_id)
            assert s2.remaining_usd == pytest.approx(9.60, abs=1e-6)

            # Settle at $0.25 -> live balance reflects $9.75
            await budget.settle(tenant_id, "req_rp_1", 1, 0.25, limits=limits)
            s3 = await loader.load(tenant_id)
            assert s3.remaining_usd == pytest.approx(9.75, abs=1e-6)

            # Invalidate cache via _LUA_INVALIDATE_TENANT_CACHE and verify reload from PG
            await loader.invalidate(tenant_id)
            assert await redis_client.get(RedisPostgresTenantLoader.cache_key(tenant_id)) is None
            s4 = await loader.load(tenant_id)
            assert s4.remaining_usd == pytest.approx(9.75, abs=1e-6)
        finally:
            await _cleanup_redis_namespace(redis_client, tenant_id)
            await redis_client.aclose()
            async with factory() as session:
                await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await session.commit()


@pytest.mark.asyncio
async def test_redis_postgres_budget_reconcile_from_db() -> None:
    import redis.asyncio as aioredis

    redis_client = aioredis.from_url(REDIS_URL)
    tenant_id = f"rp_rec_{uuid.uuid4().hex[:8]}"
    req_id = f"req_rec_{uuid.uuid4().hex[:8]}"

    async with _pg_session_factory() as factory:
        now = datetime.now(UTC)
        async with factory() as session:
            session.add(Tenant(id=tenant_id, name="Reconcile Tenant"))
            await session.flush()
            session.add(
                RequestRecord(
                    id=req_id,
                    tenant_id=tenant_id,
                    profile="balanced",
                    status="ok",
                    cost_usd=Decimal("0.040000"),
                    created_at=now,
                )
            )
            await session.flush()
            session.add(
                ModelCallRecord(
                    request_id=req_id,
                    hop=1,
                    model_id="ext-small",
                    started_at=now,
                    cost_usd=Decimal("0.040000"),
                )
            )
            await session.commit()

        guard = RedisBudgetGuard(redis_client)
        limits = BudgetLimits(daily_budget_usd=0.05, per_request_cap_usd=0.05)

        try:
            async with factory() as session:
                res = await guard.reconcile_from_db(session, lookback_days=1, now_dt=now)
                assert res["added_micro"] >= 40_000

            day = format_utc_day(now)
            keys = _ScopeKeys.for_tenant(tenant_id)
            spend_raw = await redis_client.get(keys.spend(day))
            assert int(spend_raw) == 40_000

            # Remaining budget is $0.01 -> $0.02 denied, $0.01 allowed
            assert await guard.reserve(tenant_id, "req_new", 1, 0.02, limits=limits) is False
            assert await guard.reserve(tenant_id, "req_new", 1, 0.01, limits=limits) is True
        finally:
            await _cleanup_redis_namespace(redis_client, tenant_id)
            await redis_client.aclose()
            async with factory() as session:
                await session.execute(
                    delete(ModelCallRecord).where(ModelCallRecord.request_id == req_id)
                )
                await session.execute(delete(RequestRecord).where(RequestRecord.id == req_id))
                await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await session.commit()


@pytest.mark.asyncio
async def test_redis_postgres_auth_refresh_and_audit_lifecycle() -> None:
    import redis.asyncio as aioredis

    redis_client = aioredis.from_url(REDIS_URL)
    tenant_id = f"rp_auth_{uuid.uuid4().hex[:8]}"
    email = f"rp_{uuid.uuid4().hex[:8]}@routellm.test"
    hasher = PasswordHasher()

    async with _pg_session_factory() as factory:
        async with factory() as session:
            session.add(Tenant(id=tenant_id, name="Auth Combined Tenant"))
            user = User(
                email=email,
                password_hash=hasher.hash_password("StrongAdminPass!123"),
                role="admin",
                tenant_id=tenant_id,
            )
            session.add(user)
            await session.commit()
            user_id = str(user.id)

        key_svc = ApiKeyService(factory)
        ledger_svc = AuditLedgerService(factory)
        refresh_store = RefreshTokenStore(redis_client)
        jwt_svc = JWTService(
            JWTConfig(secret="combined-redis-postgres-jwt-secret-key-at-least-64-bytes-long!!"),
            refresh_store=refresh_store,
        )

        families: list[str] = []
        try:
            # Issue & rotate refresh token in Redis for PG-backed user
            pair1 = await jwt_svc.issue_token_pair(
                user_id=user_id, role="admin", tenant_id=tenant_id
            )
            families.append(
                str(
                    jwt.decode(pair1.refresh_token, options={"verify_signature": False})[
                        "family_id"
                    ]
                )
            )
            pair2 = await jwt_svc.refresh_tokens(pair1.refresh_token)
            claims = jwt_svc.verify_access_token(pair2.access_token)
            assert claims.tenant_id == tenant_id
            assert claims.role == "admin"

            # Atomic PG ApiKey creation + AuditLedger event in shared transaction
            async with factory() as session:
                async with session.begin():
                    created = await key_svc.create_key(
                        tenant_id=tenant_id, role="client", session=session
                    )
                    await ledger_svc.append(
                        actor=email,
                        event="api_key.created",
                        tenant_id=tenant_id,
                        payload={"key_id": str(created.id), "prefix": created.prefix},
                        session=session,
                    )

            auth_ctx = await key_svc.authenticate_key(created.raw_key)
            assert auth_ctx.tenant_id == tenant_id
            rows = await ledger_svc.query(tenant_id=tenant_id)
            assert any(r.event == "api_key.created" for r in rows)
            assert (await ledger_svc.verify_chain()).valid is True
        finally:
            for fid in families:
                await redis_client.delete(RefreshTokenStore._family_key(fid))
            await redis_client.aclose()
            async with factory() as session:
                await session.execute(delete(ApiKey).where(ApiKey.tenant_id == tenant_id))
                await session.execute(delete(User).where(User.email == email))
                await session.execute(delete(Tenant).where(Tenant.id == tenant_id))
                await session.commit()
