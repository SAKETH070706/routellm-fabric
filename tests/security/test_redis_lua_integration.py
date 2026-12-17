"""Gated integration tests executing actual Redis 7 Lua scripts (requires REDIS_URL)."""

from __future__ import annotations

import asyncio
import os
import socket
import time
import uuid

import jwt
import pytest

from routellm.security.auth import (
    AuthenticationError,
    AuthUnavailableError,
    JWTConfig,
    JWTService,
    RefreshTokenStore,
)
from routellm.security.budget import (
    _TENANTS_ZSET_KEY,
    BudgetLimits,
    RedisBudgetGuard,
    _ScopeKeys,
    format_utc_day,
)
from routellm.security.ratelimit import RedisRateLimiter, RedisSpendVelocityStore

REDIS_URL = os.environ.get("REDIS_URL", "")
pytestmark = pytest.mark.skipif(not REDIS_URL, reason="REDIS_URL not set")


async def _cleanup_namespace(client: object, *tokens: str) -> None:
    """Delete only Redis keys matching the test's unique UUID tokens (never FLUSHDB)."""
    for tok in tokens:
        keys = [k async for k in client.scan_iter(match=f"*{tok}*")]  # type: ignore[attr-defined]
        if keys:
            await client.delete(*keys)  # type: ignore[attr-defined]
        await client.srem("budget:tenants", tok)  # type: ignore[attr-defined]
        await client.zrem(_TENANTS_ZSET_KEY, tok)  # type: ignore[attr-defined]


def _unused_local_port() -> int:
    """Allocate and immediately close an ephemeral TCP port on 127.0.0.1."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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
        reaped = await guard.reap_expired(
            now_ts=time.time() + 2, max_tenants_per_pass=1000
        )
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
        await _cleanup_namespace(client, ns)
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
        assert z >= 3.0
    finally:
        await _cleanup_namespace(client, key_id)
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_concurrent_budget_caps_and_idempotency() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    ns = f"it_conc_{uuid.uuid4().hex[:8]}"
    guard = RedisBudgetGuard(client, reservation_ttl_s=30)
    limits = BudgetLimits(daily_budget_usd=0.05, per_request_cap_usd=0.05)

    try:
        # 20 concurrent $0.01 reservations against a $0.05 daily budget -> at most 5 succeed.
        results = await asyncio.gather(
            *[
                guard.reserve(ns, f"req_{i}", 1, 0.01, limits=limits)
                for i in range(20)
            ]
        )
        winners = [i for i, ok in enumerate(results) if ok]
        assert len(winners) == 5

        # Idempotent repeat for a winning reservation succeeds; new request fails.
        assert await guard.reserve(ns, f"req_{winners[0]}", 1, 0.01, limits=limits) is True
        assert await guard.reserve(ns, "req_extra", 1, 0.01, limits=limits) is False

        # Settle all winning reservations concurrently and verify 0 settled spend above cap.
        outcomes = await asyncio.gather(
            *[
                guard.settle(ns, f"req_{i}", 1, 0.01, limits=limits)
                for i in winners
            ]
        )
        assert all(o.ok for o in outcomes)
        # Repeat settle is idempotent (ALREADY_SETTLED) and does not double-count.
        dup = await guard.settle(ns, f"req_{winners[0]}", 1, 0.01, limits=limits)
        assert dup.status == "ALREADY_SETTLED"

        day = format_utc_day()
        keys = _ScopeKeys.for_tenant(ns)
        spend_raw = await client.get(keys.spend(day))
        held_raw = await client.get(keys.held)
        assert int(spend_raw) == 50_000
        assert int(held_raw or 0) == 0
    finally:
        await _cleanup_namespace(client, ns)
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_ratelimit_flood_concurrency_and_retry_after() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    key_id = f"k_flood_{uuid.uuid4().hex[:8]}"
    limiter = RedisRateLimiter(client, concurrency_lease_s=5)

    try:
        # 12 concurrent requests against rpm_limit=4 -> 4 allowed, 8 rejected with Retry-After.
        rpm_res = await asyncio.gather(
            *[
                limiter.check_and_consume(key_id, est_tokens=10, rpm_limit=4, tpm_limit=10_000)
                for _ in range(12)
            ]
        )
        allowed = [r for r in rpm_res if r.allowed]
        denied = [r for r in rpm_res if not r.allowed]
        assert len(allowed) == 4
        assert len(denied) == 8
        assert all(r.retry_after_s >= 1 and r.reason == "RPM_EXCEEDED" for r in denied)

        # Concurrent slot acquisition against max_concurrency=2 -> exactly 2 succeed.
        conc_res = await asyncio.gather(
            *[
                limiter.acquire_concurrency(key_id, f"req_{i}", max_concurrency=2)
                for i in range(6)
            ]
        )
        conc_ok = [r for r in conc_res if r.allowed]
        conc_no = [r for r in conc_res if not r.allowed]
        assert len(conc_ok) == 2
        assert len(conc_no) == 4
        for r in conc_ok:
            assert r.lease_id is not None
            await limiter.release_concurrency(key_id, r.lease_id)
    finally:
        await _cleanup_namespace(client, key_id)
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_refresh_token_rotation_replay_and_concurrency() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    store = RefreshTokenStore(client)
    jwt_svc = JWTService(
        JWTConfig(secret="super-secret-jwt-key-for-redis7-integration-testing-64bytes!!"),
        refresh_store=store,
    )
    user_id = f"user_{uuid.uuid4().hex[:8]}"

    families: list[str] = []
    try:
        pair1 = await jwt_svc.issue_token_pair(user_id=user_id, role="admin", tenant_id="t1")
        fam1 = str(
            jwt.decode(pair1.refresh_token, options={"verify_signature": False})["family_id"]
        )
        families.append(fam1)
        pair2 = await jwt_svc.refresh_tokens(pair1.refresh_token)
        assert pair2.refresh_token != pair1.refresh_token

        # Replay of pair1 revokes the entire family, so pair2 is also rejected.
        with pytest.raises(AuthenticationError):
            await jwt_svc.refresh_tokens(pair1.refresh_token)
        with pytest.raises(AuthenticationError):
            await jwt_svc.refresh_tokens(pair2.refresh_token)

        # Concurrent rotation of the same fresh refresh token -> at most 1 succeeds.
        pair3 = await jwt_svc.issue_token_pair(user_id=user_id, role="viewer", tenant_id="t1")
        fam3 = str(
            jwt.decode(pair3.refresh_token, options={"verify_signature": False})["family_id"]
        )
        families.append(fam3)
        conc = await asyncio.gather(
            jwt_svc.refresh_tokens(pair3.refresh_token),
            jwt_svc.refresh_tokens(pair3.refresh_token),
            return_exceptions=True,
        )
        successes = [c for c in conc if not isinstance(c, Exception)]
        failures = [c for c in conc if isinstance(c, AuthenticationError)]
        assert len(successes) == 1
        assert len(failures) == 1
    finally:
        for fid in families:
            await client.delete(RefreshTokenStore._family_key(fid))
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_velocity_ttl_and_concurrency() -> None:
    import redis.asyncio as aioredis

    client = aioredis.from_url(REDIS_URL)
    key_id = f"vel_{uuid.uuid4().hex[:8]}"
    velocity = RedisSpendVelocityStore(client, min_samples=3, z_threshold=3.0)

    try:
        await asyncio.gather(
            *[velocity.record_and_check(key_id, 0.001) for _ in range(5)]
        )
        spike, z = await velocity.record_and_check(key_id, 0.10)
        assert spike is True
        assert z >= 3.0
        ttl = await client.ttl(f"velocity:{{k:{key_id}}}")
        assert ttl > 0
    finally:
        await _cleanup_namespace(client, key_id)
        await client.aclose()


@pytest.mark.asyncio
async def test_real_redis_unavailable_and_fail_closed_behavior() -> None:
    import redis.asyncio as aioredis

    closed_port = _unused_local_port()
    bad_client = aioredis.from_url(
        f"redis://127.0.0.1:{closed_port}/0", socket_connect_timeout=0.2
    )
    guard = RedisBudgetGuard(bad_client, redis_timeout_s=0.3)
    store = RefreshTokenStore(bad_client, timeout_s=0.3)
    limits = BudgetLimits(daily_budget_usd=5.0, per_request_cap_usd=1.0)

    try:
        # Paid reservation must fail closed; zero-cost reservation must be allowed.
        assert await guard.reserve("t_down", "req_paid", 1, 0.02, limits=limits) is False
        assert await guard.reserve("t_down", "req_free", 1, 0.0, limits=limits) is True

        with pytest.raises(AuthUnavailableError):
            await store.register_family(
                family_id="fam_down", jti="jti_1", user_id="u1", ttl_s=60
            )
    finally:
        await bad_client.aclose()
