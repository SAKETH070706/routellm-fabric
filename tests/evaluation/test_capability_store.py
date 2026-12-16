"""Unit tests for BetaCapabilityStore, backends, and caches."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from routellm.contracts.models import CapabilityStore
from routellm.evaluation.capability_store import (
    BetaCapabilityStore,
    CapabilityBackend,
    CapabilityCache,
    CapabilityState,
    InMemoryBackend,
    InMemoryCache,
    PostgresCapabilityBackend,
    RedisCapabilityCache,
    make_cache_key,
)


class _RecordingBackend:
    """Wrapper around InMemoryBackend that records method call order."""

    def __init__(self, inner: InMemoryBackend, events: list[str]) -> None:
        self._inner = inner
        self._events = events
        self.get_calls = 0

    async def get(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> CapabilityState | None:
        self.get_calls += 1
        self._events.append("backend.get")
        return await self._inner.get(model_id, task_class, bucket)

    async def upsert(self, state: CapabilityState) -> None:
        self._events.append("backend.upsert")
        await self._inner.upsert(state)

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        self._events.append("backend.set_degraded")
        await self._inner.set_degraded(model_id, task_class, degraded)

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        self._events.append("backend.is_degraded")
        return await self._inner.is_degraded(model_id, task_class)


class _RecordingCache:
    """Wrapper around InMemoryCache that records method call order."""

    def __init__(self, inner: InMemoryCache, events: list[str]) -> None:
        self._inner = inner
        self._events = events

    async def get(self, key: str) -> CapabilityState | None:
        self._events.append("cache.get")
        return await self._inner.get(key)

    async def set(self, key: str, state: CapabilityState) -> None:
        self._events.append("cache.set")
        await self._inner.set(key, state)

    async def delete(self, key: str) -> None:
        self._events.append("cache.delete")
        await self._inner.delete(key)


class _FakePostgresPool:
    """Offline fake asyncpg-like pool for testing PostgresCapabilityBackend."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.queries: list[tuple[str, tuple[object, ...]]] = []

    async def fetchrow(self, query: str, *args: object) -> Mapping[str, Any] | None:
        self.queries.append((query, args))
        if "BOOL_OR(degraded)" in query:
            model_id, task_class = str(args[0]), str(args[1])
            degraded = any(
                row["degraded"]
                for (m, tc, _), row in self.rows.items()
                if m == model_id and tc == task_class
            )
            return {"degraded": degraded}
        key = (str(args[0]), str(args[1]), str(args[2]))
        return self.rows.get(key)

    async def execute(self, query: str, *args: object) -> str | None:
        self.queries.append((query, args))
        if "INSERT INTO capability_state" in query:
            assert isinstance(args[3], (int, float))
            assert isinstance(args[4], (int, float))
            assert isinstance(args[5], int)
            key = (str(args[0]), str(args[1]), str(args[2]))
            self.rows[key] = {
                "model_id": str(args[0]),
                "task_class": str(args[1]),
                "bucket": str(args[2]),
                "alpha": float(args[3]),
                "beta": float(args[4]),
                "n_obs": args[5],
                "degraded": bool(args[6]),
            }
        elif "UPDATE capability_state" in query:
            model_id, task_class, degraded = str(args[0]), str(args[1]), bool(args[2])
            for (m, tc, _), row in self.rows.items():
                if m == model_id and tc == task_class:
                    row["degraded"] = degraded
        return "OK"


class _FakeRedisClient:
    """Offline fake async Redis client for testing RedisCapabilityCache."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.last_ttl: int | None = None

    async def get(self, name: str) -> str | bytes | None:
        return self.data.get(name)

    async def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
    ) -> object:
        self.data[name] = value
        self.last_ttl = ex
        return True

    async def delete(self, *names: str) -> object:
        removed = 0
        for name in names:
            if name in self.data:
                del self.data[name]
                removed += 1
        return removed


def test_beta_capability_store_satisfies_protocols() -> None:
    """BetaCapabilityStore and in-memory adapters satisfy runtime protocols."""
    backend: CapabilityBackend = InMemoryBackend()
    cache: CapabilityCache = InMemoryCache()
    store: CapabilityStore = BetaCapabilityStore(backend=backend, cache=cache)

    assert isinstance(backend, CapabilityBackend)
    assert isinstance(cache, CapabilityCache)
    assert isinstance(store, CapabilityStore)


@pytest.mark.asyncio
async def test_default_prior_and_custom_prior_overrides() -> None:
    """q_hat returns default prior mean (2/3, 0) or matching override."""
    store = BetaCapabilityStore(
        default_prior=(2.0, 1.0),
        prior_overrides={("claude-sonnet", "math", "hard"): (8.0, 2.0)},
    )

    default_mean, default_n = await store.q_hat("gpt-4o-mini", "factual_qa", "short")
    assert default_mean == pytest.approx(2.0 / 3.0)
    assert default_n == 0

    override_mean, override_n = await store.q_hat("claude-sonnet", "math", "hard")
    assert override_mean == pytest.approx(0.8)
    assert override_n == 0


@pytest.mark.asyncio
async def test_update_math_decay_weights_and_n_obs() -> None:
    """update() applies 0.995 decay, adds weight to alpha/beta, and increments n_obs."""
    backend = InMemoryBackend()
    store = BetaCapabilityStore(
        backend=backend,
        cache=InMemoryCache(),
        default_prior=(2.0, 1.0),
        decay=0.995,
    )

    # First observation: success=True, default weight=1.0
    await store.update("gpt-4o-mini", "code", "medium", success=True)
    expected_alpha_1 = 2.0 * 0.995 + 1.0
    expected_beta_1 = 1.0 * 0.995
    mean_1, n_1 = await store.q_hat("gpt-4o-mini", "code", "medium")
    assert n_1 == 1
    assert mean_1 == pytest.approx(expected_alpha_1 / (expected_alpha_1 + expected_beta_1))

    # Second observation: success=False, weight=2.5
    await store.update("gpt-4o-mini", "code", "medium", success=False, weight=2.5)
    expected_alpha_2 = expected_alpha_1 * 0.995
    expected_beta_2 = expected_beta_1 * 0.995 + 2.5
    mean_2, n_2 = await store.q_hat("gpt-4o-mini", "code", "medium")
    assert n_2 == 2
    assert mean_2 == pytest.approx(expected_alpha_2 / (expected_alpha_2 + expected_beta_2))

    # Confirm persisted state matches exact alpha/beta/n_obs.
    persisted = await backend.get("gpt-4o-mini", "code", "medium")
    assert persisted is not None
    assert persisted.alpha == pytest.approx(expected_alpha_2)
    assert persisted.beta == pytest.approx(expected_beta_2)
    assert persisted.n_obs == 2


@pytest.mark.asyncio
async def test_read_through_cache_hit_miss_and_write_order() -> None:
    """Cache miss loads backend & fills cache; cache hit skips backend; update writes DB first."""
    events: list[str] = []
    raw_backend = InMemoryBackend()
    raw_cache = InMemoryCache()
    await raw_backend.upsert(
        CapabilityState(
            model_id="gpt-4o-mini",
            task_class="math",
            bucket="easy",
            alpha=9.0,
            beta=1.0,
            n_obs=7,
            degraded=False,
        )
    )

    backend = _RecordingBackend(raw_backend, events)
    cache = _RecordingCache(raw_cache, events)
    store = BetaCapabilityStore(backend=backend, cache=cache)

    # 1. Cold read: cache miss -> backend.get -> cache.set
    q1, n1 = await store.q_hat("gpt-4o-mini", "math", "easy")
    assert q1 == pytest.approx(0.9)
    assert n1 == 7
    assert backend.get_calls == 1
    assert events == ["cache.get", "backend.get", "cache.set"]

    # 2. Warm read: cache hit -> zero backend calls
    events.clear()
    q2, n2 = await store.q_hat("gpt-4o-mini", "math", "easy")
    assert q2 == pytest.approx(0.9)
    assert n2 == 7
    assert backend.get_calls == 1
    assert events == ["cache.get"]

    # 3. Update: writes to backend.upsert BEFORE cache.set
    events.clear()
    await store.update("gpt-4o-mini", "math", "easy", success=True)
    assert events.index("backend.upsert") < events.index("cache.set")


@pytest.mark.asyncio
async def test_set_degraded_and_is_degraded_invalidates_cache() -> None:
    """set_degraded updates backend status and invalidates cached slice entries."""
    backend = InMemoryBackend()
    cache = InMemoryCache()
    store = BetaCapabilityStore(backend=backend, cache=cache)

    assert await store.is_degraded("m1", "reasoning") is False

    # Warm the cache for a bucket, then mark degraded.
    await store.q_hat("m1", "reasoning", "hard")
    cache_key = make_cache_key("m1", "reasoning", "hard")
    assert await cache.get(cache_key) is not None

    await store.set_degraded("m1", "reasoning", True)
    assert await store.is_degraded("m1", "reasoning") is True
    assert await cache.get(cache_key) is None

    # Re-warming cache picks up degraded=True from backend.
    await store.q_hat("m1", "reasoning", "hard")
    refreshed = await cache.get(cache_key)
    assert refreshed is not None
    assert refreshed.degraded is True

    await store.set_degraded("m1", "reasoning", False)
    assert await store.is_degraded("m1", "reasoning") is False


@pytest.mark.asyncio
async def test_postgres_backend_and_redis_cache_adapters_offline() -> None:
    """Production adapters serialize and execute parameterized SQL/Redis calls offline."""
    pool = _FakePostgresPool()
    redis_client = _FakeRedisClient()
    backend = PostgresCapabilityBackend(pool)
    cache = RedisCapabilityCache(redis_client, ttl_seconds=300)
    store = BetaCapabilityStore(backend=backend, cache=cache, decay=0.995)

    await store.update("m-pg", "extraction", "json", success=True, weight=1.0)
    key = make_cache_key("m-pg", "extraction", "json")
    assert key in redis_client.data
    assert redis_client.last_ttl == 300

    # Clear Redis to force Postgres SELECT on read-through.
    await cache.delete(key)
    assert key not in redis_client.data

    mean, n_obs = await store.q_hat("m-pg", "extraction", "json")
    assert n_obs == 1
    assert mean == pytest.approx((2.0 * 0.995 + 1.0) / (2.0 * 0.995 + 1.0 + 0.995))
    assert key in redis_client.data

    await store.set_degraded("m-pg", "extraction", True)
    assert await store.is_degraded("m-pg", "extraction") is True
