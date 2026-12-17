"""Gated integration tests executing actual Redis 7 Lua scripts (requires REDIS_URL)."""

from __future__ import annotations

import asyncio
import os
import time
import uuid

import pytest

from routellm.security.budget import (
    BudgetLimits,
    RedisBudgetGuard,
    _ScopeKeys,
    format_utc_day,
)
from routellm.security.ratelimit import RedisRateLimiter, RedisSpendVelocityStore

REDIS_URL = os.environ.get("REDIS_URL", "")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="REDIS_URL not set")


@pytest.mark.asyncio
async def test_real_redis_lua_budget_lifecycle_and_rebuild() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    ns = f"it_{uuid.uuid4().hex[:8]}"
    guard = RedisBudgetGuard(client, reservation_ttl_s=1)
    limits = BudgetLimits(daily_budget_usd=0.20, per_request_cap_usd=0.05)

    try:
        assert await guard.reserve(ns, "req_1", 1, 0.03, limits=limits) is True
        # Idempotent same hop
        assert await guard.reserve(ns, "req_1", 1, 0.03, limits=limits) is True
        # Exceeds per_request_cap on hop 2
        assert await guard.reserve(ns, "req_1", 2, 0.03, limits=limits) is False

        out = await guard.settle(ns, "req_1", 1, 0.02, limits=limits)
        assert out.ok is True
        assert out.status == "SETTLED"

        # Now hop 2 fits under per_request_cap (0.02 + 0.03 <= 0.05)
        assert await guard.reserve(ns, "req_1", 2, 0.03, limits=limits) is True
        await asyncio.sleep(1.2)
        reaped = await guard.reap_expired(now_ts=time.time() + 2)
        assert reaped >= 1

        # Late settle restores actual to req_total
        late = await guard.settle(ns, "req_1", 2, 0.025, limits=limits)
        assert late.status == "LATE_SETTLED"

        # Spend rebuild against real Redis Lua HSCAN + live buffer
        day = format_utc_day()
        keys = _ScopeKeys.for_tenant(ns)
        await client.delete(keys.spend(day))
        assert await guard.reserve(ns, "req_2", 1, 0.01, limits=limits) is False
        rebuilt = await guard.rebuild_spend_from_log(ns, day, batch_size=2)
        assert rebuilt == 45_000
        assert await guard.reserve(ns, "req_2", 1, 0.01, limits=limits) is True
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_lua_ratelimit_concurrency_and_velocity() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    key_id = f"k_{uuid.uuid4().hex[:8]}"
    limiter = RedisRateLimiter(client, concurrency_lease_s=2)
    velocity = RedisSpendVelocityStore(client, min_samples=3, z_threshold=3.0)

    try:
        r1 = await limiter.check_and_consume(
            key_id, est_tokens=100, rpm_limit=2, tpm_limit=150
        )
        assert r1.allowed is True
        # TPM fails without consuming the second RPM token
        r2 = await limiter.check_and_consume(
            key_id, est_tokens=100, rpm_limit=2, tpm_limit=150
        )
        assert r2.allowed is False
        assert r2.reason == "TPM_EXCEEDED"
        r3 = await limiter.check_and_consume(
            key_id, est_tokens=40, rpm_limit=2, tpm_limit=150
        )
        assert r3.allowed is True

        async with limiter.concurrency_slot(key_id, "req_a", max_concurrency=1) as c1:
            assert c1.allowed is True
            c2 = await limiter.acquire_concurrency(key_id, "req_a", max_concurrency=1)
            assert c2.allowed is False

        for _ in range(4):
            flagged, _ = await velocity.record_and_check(key_id, 0.001)
            assert flagged is False
        spike, z = await velocity.record_and_check(key_id, 0.05)
        assert spike is True
        assert z > 3.0
    finally:
        await client.aclose()
