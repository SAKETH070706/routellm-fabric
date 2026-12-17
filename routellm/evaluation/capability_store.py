"""Beta posterior CapabilityStore with read-through caching and pluggable storage."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

logger = logging.getLogger(__name__)


class CapabilityState(BaseModel):
    """Beta posterior parameters and observation metadata for a model slice."""

    model_id: str
    task_class: str
    bucket: str
    alpha: float
    beta: float
    n_obs: int = 0
    degraded: bool = False


@runtime_checkable
class CapabilityBackend(Protocol):
    """Permanent storage protocol for capability posterior states."""

    async def get(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> CapabilityState | None:
        """Fetch stored state for (model_id, task_class, bucket), or None."""
        ...

    async def upsert(self, state: CapabilityState) -> None:
        """Insert or update the stored state."""
        ...

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        """Persist the degraded flag for (model_id, task_class)."""
        ...

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        """Return whether (model_id, task_class) is currently marked degraded."""
        ...


@runtime_checkable
class CapabilityCache(Protocol):
    """Fast read-through cache protocol for capability states."""

    async def get(self, key: str) -> CapabilityState | None:
        """Return cached CapabilityState for key, or None on miss."""
        ...

    async def set(self, key: str, state: CapabilityState) -> None:
        """Store CapabilityState under key."""
        ...

    async def delete(self, key: str) -> None:
        """Evict key from the cache if present."""
        ...


class AsyncPostgresPool(Protocol):
    """Minimal async PostgreSQL client/pool interface (e.g., asyncpg)."""

    async def fetchrow(self, query: str, *args: object) -> Mapping[str, Any] | None:
        """Execute a query returning at most one row mapping."""
        ...

    async def execute(self, query: str, *args: object) -> str | None:
        """Execute a statement without returning rows."""
        ...


class AsyncRedisClient(Protocol):
    """Minimal async Redis client interface (e.g., redis.asyncio.Redis)."""

    async def get(self, name: str) -> str | bytes | None:
        """Fetch raw string/bytes value for key."""
        ...

    async def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
    ) -> object:
        """Store string value under key with optional TTL."""
        ...

    async def delete(self, *names: str) -> object:
        """Delete one or more keys."""
        ...


def make_cache_key(model_id: str, task_class: str, bucket: str) -> str:
    """Build the canonical cache key for a capability slice."""
    return f"cap:{model_id}:{task_class}:{bucket}"


class InMemoryBackend:
    """In-memory CapabilityBackend for offline testing and local runs."""

    def __init__(self) -> None:
        """Initialize empty state and degraded-flag stores."""
        self._states: dict[tuple[str, str, str], CapabilityState] = {}
        self._degraded: dict[tuple[str, str], bool] = {}

    async def get(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> CapabilityState | None:
        """Return a copy of the stored state if present."""
        state = self._states.get((model_id, task_class, bucket))
        return state.model_copy() if state is not None else None

    async def upsert(self, state: CapabilityState) -> None:
        """Store a defensive copy of the capability state."""
        key = (state.model_id, state.task_class, state.bucket)
        flag_key = (state.model_id, state.task_class)
        degraded = self._degraded.get(flag_key, state.degraded)
        self._states[key] = state.model_copy(update={"degraded": degraded})

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        """Set degraded flag for (model_id, task_class) across stored buckets."""
        self._degraded[(model_id, task_class)] = degraded
        for key, existing in list(self._states.items()):
            if key[0] == model_id and key[1] == task_class:
                self._states[key] = existing.model_copy(update={"degraded": degraded})

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        """Return the stored degraded flag for (model_id, task_class)."""
        return self._degraded.get((model_id, task_class), False)


class InMemoryCache:
    """In-memory CapabilityCache for offline testing and local runs."""

    def __init__(self) -> None:
        """Initialize an empty dictionary cache."""
        self._store: dict[str, CapabilityState] = {}

    async def get(self, key: str) -> CapabilityState | None:
        """Return a copy of the cached state, or None on miss."""
        state = self._store.get(key)
        return state.model_copy() if state is not None else None

    async def set(self, key: str, state: CapabilityState) -> None:
        """Store a defensive copy of state under key."""
        self._store[key] = state.model_copy()

    async def delete(self, key: str) -> None:
        """Remove key from the cache if it exists."""
        self._store.pop(key, None)


class PostgresCapabilityBackend:
    """PostgreSQL-backed CapabilityBackend using parameterized SQL."""

    _SELECT_SQL = """
        SELECT model_id, task_class, bucket, alpha, beta, n_obs, degraded
        FROM capability_state
        WHERE model_id = $1 AND task_class = $2 AND bucket = $3
    """

    _UPSERT_SQL = """
        INSERT INTO capability_state (
            model_id, task_class, bucket, alpha, beta, n_obs, degraded
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (model_id, task_class, bucket)
        DO UPDATE SET
            alpha = EXCLUDED.alpha,
            beta = EXCLUDED.beta,
            n_obs = EXCLUDED.n_obs,
            degraded = EXCLUDED.degraded
    """

    _SET_DEGRADED_SQL = """
        UPDATE capability_state
        SET degraded = $3
        WHERE model_id = $1 AND task_class = $2
    """

    _IS_DEGRADED_SQL = """
        SELECT COALESCE(BOOL_OR(degraded), FALSE) AS degraded
        FROM capability_state
        WHERE model_id = $1 AND task_class = $2
    """

    def __init__(self, pool: AsyncPostgresPool) -> None:
        """Initialize with an injected async PostgreSQL pool/connection."""
        self._pool = pool

    async def get(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> CapabilityState | None:
        """Query capability_state for (model_id, task_class, bucket)."""
        row = await self._pool.fetchrow(self._SELECT_SQL, model_id, task_class, bucket)
        if row is None:
            return None
        return CapabilityState(
            model_id=str(row["model_id"]),
            task_class=str(row["task_class"]),
            bucket=str(row["bucket"]),
            alpha=float(row["alpha"]),
            beta=float(row["beta"]),
            n_obs=int(row["n_obs"]),
            degraded=bool(row["degraded"]),
        )

    async def upsert(self, state: CapabilityState) -> None:
        """Persist CapabilityState with INSERT ... ON CONFLICT DO UPDATE."""
        await self._pool.execute(
            self._UPSERT_SQL,
            state.model_id,
            state.task_class,
            state.bucket,
            state.alpha,
            state.beta,
            state.n_obs,
            state.degraded,
        )

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        """Update degraded status for all buckets of (model_id, task_class)."""
        await self._pool.execute(
            self._SET_DEGRADED_SQL,
            model_id,
            task_class,
            degraded,
        )

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        """Return True if any bucket for (model_id, task_class) is marked degraded."""
        row = await self._pool.fetchrow(self._IS_DEGRADED_SQL, model_id, task_class)
        if row is None:
            return False
        return bool(row["degraded"])


class RedisCapabilityCache:
    """Redis-backed CapabilityCache serializing CapabilityState as JSON."""

    def __init__(
        self,
        client: AsyncRedisClient,
        ttl_seconds: int | None = None,
    ) -> None:
        """Initialize with an injected async Redis client and optional TTL."""
        self._client = client
        self._ttl_seconds = ttl_seconds

    async def get(self, key: str) -> CapabilityState | None:
        """Deserialize CapabilityState JSON from Redis, or return None on miss."""
        raw = await self._client.get(key)
        if raw is None:
            return None
        payload = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        return CapabilityState.model_validate_json(payload)

    async def set(self, key: str, state: CapabilityState) -> None:
        """Serialize CapabilityState to JSON and store under key."""
        payload = state.model_dump_json()
        if self._ttl_seconds is not None:
            await self._client.set(key, payload, ex=self._ttl_seconds)
        else:
            await self._client.set(key, payload)

    async def delete(self, key: str) -> None:
        """Delete key from Redis."""
        await self._client.delete(key)


class BetaCapabilityStore:
    """Beta-Bernoulli capability store with exponential decay and read-through cache."""

    def __init__(
        self,
        backend: CapabilityBackend | None = None,
        cache: CapabilityCache | None = None,
        *,
        default_prior: tuple[float, float] = (2.0, 1.0),
        prior_overrides: (Mapping[tuple[str, str, str], tuple[float, float]] | None) = None,
        decay: float = 0.995,
    ) -> None:
        """Configure backend, cache, Beta priors, and forgetting decay factor."""
        if default_prior[0] <= 0 or default_prior[1] <= 0:
            raise ValueError("default_prior alpha and beta must be positive")
        if not (0.0 < decay <= 1.0):
            raise ValueError("decay must lie in (0.0, 1.0]")

        self._backend: CapabilityBackend = backend if backend is not None else InMemoryBackend()
        self._cache: CapabilityCache = cache if cache is not None else InMemoryCache()
        self._default_prior = default_prior
        self._prior_overrides: dict[tuple[str, str, str], tuple[float, float]] = (
            dict(prior_overrides) if prior_overrides is not None else {}
        )
        for model_id, task_class, bucket in self._prior_overrides:
            if (
                self._prior_overrides[(model_id, task_class, bucket)][0] <= 0
                or self._prior_overrides[(model_id, task_class, bucket)][1] <= 0
            ):
                raise ValueError("prior_overrides alpha and beta must be positive")

        self._decay = decay
        self._known_buckets: dict[tuple[str, str], set[str]] = {}
        for model_id, task_class, bucket in self._prior_overrides:
            self._track_bucket(model_id, task_class, bucket)

    def _track_bucket(self, model_id: str, task_class: str, bucket: str) -> None:
        """Remember observed buckets per (model_id, task_class) for cache invalidation."""
        self._known_buckets.setdefault((model_id, task_class), set()).add(bucket)

    def _prior_for(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> tuple[float, float]:
        """Return the Beta (alpha, beta) prior for a capability slice."""
        return self._prior_overrides.get(
            (model_id, task_class, bucket),
            self._default_prior,
        )

    async def _load_or_init(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> tuple[CapabilityState, bool]:
        """Load state from cache -> backend -> prior; return (state, cache_hit)."""
        key = make_cache_key(model_id, task_class, bucket)
        cached = await self._cache.get(key)
        if cached is not None:
            return cached, True

        stored = await self._backend.get(model_id, task_class, bucket)
        if stored is not None:
            await self._cache.set(key, stored)
            return stored, False

        alpha, beta = self._prior_for(model_id, task_class, bucket)
        degraded = await self._backend.is_degraded(model_id, task_class)
        initialized = CapabilityState(
            model_id=model_id,
            task_class=task_class,
            bucket=bucket,
            alpha=alpha,
            beta=beta,
            n_obs=0,
            degraded=degraded,
        )
        await self._cache.set(key, initialized)
        return initialized, False

    async def q_hat(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> tuple[float, int]:
        """Return (posterior_mean, n_obs) using read-through caching."""
        self._track_bucket(model_id, task_class, bucket)
        state, _ = await self._load_or_init(model_id, task_class, bucket)
        mean = state.alpha / (state.alpha + state.beta)

        logger.debug(
            "capability_q_hat model_id=%s task_class=%s bucket=%s "
            "alpha=%.4f beta=%.4f n_obs=%d degraded=%s",
            model_id,
            task_class,
            bucket,
            state.alpha,
            state.beta,
            state.n_obs,
            state.degraded,
        )
        return (mean, state.n_obs)

    async def update(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
        success: bool,
        weight: float = 1.0,
    ) -> None:
        """Apply exponential decay + Beta observation update (backend first, then cache)."""
        self._track_bucket(model_id, task_class, bucket)
        current, _ = await self._load_or_init(model_id, task_class, bucket)

        alpha = current.alpha * self._decay + (weight if success else 0.0)
        beta = current.beta * self._decay + (0.0 if success else weight)
        updated = CapabilityState(
            model_id=model_id,
            task_class=task_class,
            bucket=bucket,
            alpha=alpha,
            beta=beta,
            n_obs=current.n_obs + 1,
            degraded=current.degraded,
        )

        # Persist to permanent backend before updating cache so cache never leads DB.
        await self._backend.upsert(updated)
        await self._cache.set(make_cache_key(model_id, task_class, bucket), updated)

        logger.debug(
            "capability_update model_id=%s task_class=%s bucket=%s "
            "alpha=%.4f beta=%.4f n_obs=%d degraded=%s",
            model_id,
            task_class,
            bucket,
            updated.alpha,
            updated.beta,
            updated.n_obs,
            updated.degraded,
        )

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        """Return True if (model_id, task_class) is flagged degraded."""
        degraded = await self._backend.is_degraded(model_id, task_class)
        logger.debug(
            "capability_is_degraded model_id=%s task_class=%s degraded=%s",
            model_id,
            task_class,
            degraded,
        )
        return degraded

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        """Persist degraded flag in backend and invalidate cached bucket entries."""
        await self._backend.set_degraded(model_id, task_class, degraded)
        for bucket in self._known_buckets.get((model_id, task_class), ()):
            await self._cache.delete(make_cache_key(model_id, task_class, bucket))

        logger.debug(
            "capability_set_degraded model_id=%s task_class=%s degraded=%s",
            model_id,
            task_class,
            degraded,
        )
