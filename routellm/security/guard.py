"""M5.3 SecurityGuard (Guard protocol) and RedisPostgresTenantLoader (TenantLoader)."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, NoReturn, cast

from prometheus_client import Counter
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from routellm.contracts.models import RiskReport, RouteRequest, TenantState
from routellm.db.models import Tenant
from routellm.gateway.config import SecurityConfig
from routellm.gateway.tenant_loader import TenantLoader
from routellm.security.abuse import AbuseDetector, SpendVelocityTracker
from routellm.security.budget import (
    GUARD_LATENCY_MS,
    BudgetLimits,
    RedisBudgetGuard,
    SettlementOutcome,
    _ScopeKeys,
    encode_key_component,
    format_utc_day,
    micro_to_usd,
    usd_to_micro,
)
from routellm.security.injection import CanaryRegistry, InjectionDetector
from routellm.security.output_guard import OutputGuard
from routellm.security.ratelimit import (
    VELOCITY_ANOMALIES,
    RedisRateLimiter,
    RedisSpendVelocityStore,
)

logger = logging.getLogger("routellm.security.guard")

TENANT_LOADER_EVENTS = Counter(
    "routellm_tenant_loader_events_total",
    "Tenant loader lookup and fallback outcomes",
    ["outcome"],
)

SECURITY_SCREEN_EVENTS = Counter(
    "routellm_security_screen_events_total",
    "Security screen decision outcomes",
    ["action"],
)

_ACTION_RANK: dict[Literal["allow", "flag", "block"], int] = {
    "allow": 0,
    "flag": 1,
    "block": 2,
}

_VALID_PRIVACY_POLICIES = ("redact_then_external", "local_only")
_VALID_LOCALITIES = ("external", "local", None)
_MAX_RECENT_OUTCOMES = 4096
_MAX_FALLBACK_POLICIES = 4096
_DEFAULT_VER_KEY_MIN_TTL_S = 86_400

# Atomic same-slot balance read mirroring _LUA_RESERVE rebuild/suspect fail-closed conditions.
_LUA_READ_LIVE_BALANCE = """
-- KEYS: [1:spend, 2:held, 3:held_suspect, 4:spend_rebuild_lock,
--        5:spend_live_buf, 6:spend_agg_live_buf, 7:settled_log, 8:settled_agg_log]
if redis.call("EXISTS", KEYS[3]) == 1 then
    return {0, "HELD_SUSPECT"}
end
if redis.call("EXISTS", KEYS[4]) == 1
   or redis.call("HLEN", KEYS[5]) > 0
   or redis.call("HLEN", KEYS[6]) > 0 then
    return {0, "REBUILD_IN_PROGRESS"}
end
local raw_spend = redis.call("GET", KEYS[1])
if raw_spend == false
   and (redis.call("EXISTS", KEYS[7]) == 1 or redis.call("EXISTS", KEYS[8]) == 1) then
    return {0, "REBUILD_REQUIRED"}
end
local raw_held = redis.call("GET", KEYS[2])
return {
    1,
    raw_spend == false and "" or tostring(raw_spend),
    raw_held == false and "" or tostring(raw_held)
}
"""

# Atomic same-slot cache invalidation: delete policy cache and bump monotonic version counter.
_LUA_INVALIDATE_TENANT_CACHE = """
-- KEYS: [1:cache_key, 2:ver_key]
-- ARGV: [1:ver_ttl_s]
local ttl = tonumber(ARGV[1])
redis.call("DEL", KEYS[1])
local ver = redis.call("INCR", KEYS[2])
if ttl ~= nil and ttl > 0 then
    redis.call("EXPIRE", KEYS[2], ttl)
end
return ver
"""

# Atomic same-slot CAS backfill: write cache only if tenant_cfg_ver is unchanged since DB query.
_LUA_BACKFILL_TENANT_CACHE = """
-- KEYS: [1:cache_key, 2:ver_key]
-- ARGV: [1:expected_ver, 2:payload_json, 3:cache_ttl_s]
local expected = tostring(ARGV[1])
local ttl = tonumber(ARGV[3])
if ttl == nil or ttl <= 0 then
    return 0
end
local cur = redis.call("GET", KEYS[2])
if expected == "" then
    if cur ~= false then
        return 0
    end
else
    if cur == false or tostring(cur) ~= expected then
        return 0
    end
end
redis.call("SET", KEYS[1], ARGV[2], "EX", ttl)
return 1
"""


class TenantLoaderError(RuntimeError):
    """Raised when authoritative tenant configuration cannot be loaded."""


class TenantNotFoundError(TenantLoaderError, LookupError):
    """Raised when the requested tenant does not exist in PostgreSQL."""


class TenantDataError(TenantLoaderError, ValueError):
    """Raised when tenant identifier or persisted tenant configuration is invalid."""


@dataclass(frozen=True, slots=True)
class _CachedTenantPolicy:
    """Validated subset of Tenant ORM fields mapped to TenantState and BudgetLimits."""

    tenant_id: str
    daily_budget_usd: float
    per_request_cap_usd: float
    privacy_policy: Literal["redact_then_external", "local_only"]
    premium_share_cap: float

    def to_json(self) -> str:
        return json.dumps(
            {
                "tenant_id": self.tenant_id,
                "daily_budget_usd": self.daily_budget_usd,
                "per_request_cap_usd": self.per_request_cap_usd,
                "privacy_policy": self.privacy_policy,
                "premium_share_cap": self.premium_share_cap,
            },
            separators=(",", ":"),
        )


def _decode_text(raw: Any) -> str:
    if isinstance(raw, bytes):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TenantDataError("Invalid UTF-8 tenant payload") from exc
    if isinstance(raw, str):
        return raw
    raise TenantDataError("Expected text or bytes payload")


def _reject_json_constant(token: str) -> NoReturn:
    raise TenantDataError(f"Invalid non-finite JSON constant: {token}")


def _parse_finite_float(
    val: Any, *, field_name: str, min_val: float = 0.0, max_val: float | None = None
) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float, Decimal)):
        raise TenantDataError(f"{field_name} must be numeric")
    f_val = float(val)
    if not math.isfinite(f_val):
        raise TenantDataError(f"{field_name} must be finite")
    if f_val < min_val:
        raise TenantDataError(f"{field_name} must be >= {min_val}")
    if max_val is not None and f_val > max_val:
        raise TenantDataError(f"{field_name} must be <= {max_val}")
    return f_val


def _parse_non_negative_micro(raw: Any) -> int | None:
    """Parse Redis integer micro-USD counter strictly; return None if corrupted."""
    if raw is None:
        return 0
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    if text == "":
        return 0
    if not text.isdigit():
        return None
    val = int(text)
    return val if val >= 0 else None


def _parse_ver_token(raw: Any) -> str | None:
    """Parse version token from Redis; return '' when absent or None if malformed."""
    if raw is None or raw is False:
        return ""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, (str, int)) and not isinstance(raw, bool):
        text = str(raw)
    else:
        return None
    if text == "":
        return ""
    if not text.isdigit():
        return None
    return text


def _validate_non_empty_id(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value


def _validate_tenant_id(tenant_id: Any) -> str:
    if not isinstance(tenant_id, str) or not tenant_id or not tenant_id.strip():
        raise TenantDataError("tenant_id must be a non-empty string")
    return tenant_id


def _validate_policy_fields(
    *,
    expected_tenant_id: str,
    raw_tenant_id: Any,
    raw_daily_budget: Any,
    raw_per_request_cap: Any,
    raw_privacy_policy: Any,
    raw_premium_share_cap: Any,
) -> _CachedTenantPolicy:
    if raw_tenant_id != expected_tenant_id:
        raise TenantDataError("Tenant payload ID mismatch")
    daily_budget = _parse_finite_float(
        raw_daily_budget, field_name="daily_budget_usd", min_val=0.0
    )
    per_request_cap = _parse_finite_float(
        raw_per_request_cap, field_name="per_request_cap_usd", min_val=0.0
    )
    try:
        usd_to_micro(daily_budget)
        usd_to_micro(per_request_cap)
    except ValueError as exc:
        raise TenantDataError("Tenant budget value exceeds supported MAX_MICRO_USD bounds") from exc

    premium_share_cap = _parse_finite_float(
        raw_premium_share_cap,
        field_name="premium_share_cap",
        min_val=0.0,
        max_val=1.0,
    )
    if raw_privacy_policy not in _VALID_PRIVACY_POLICIES:
        raise TenantDataError("Invalid privacy_policy")
    privacy_policy = cast(Literal["redact_then_external", "local_only"], raw_privacy_policy)
    return _CachedTenantPolicy(
        tenant_id=expected_tenant_id,
        daily_budget_usd=daily_budget,
        per_request_cap_usd=per_request_cap,
        privacy_policy=privacy_policy,
        premium_share_cap=premium_share_cap,
    )


def _policy_from_cached_json(raw: Any, *, expected_tenant_id: str) -> _CachedTenantPolicy:
    text = _decode_text(raw)
    try:
        data = json.loads(text, parse_constant=_reject_json_constant)
    except TenantDataError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise TenantDataError("Malformed cached tenant JSON") from exc
    if not isinstance(data, dict):
        raise TenantDataError("Cached tenant payload must be a JSON object")
    required = {
        "tenant_id",
        "daily_budget_usd",
        "per_request_cap_usd",
        "privacy_policy",
        "premium_share_cap",
    }
    if not required.issubset(data.keys()):
        raise TenantDataError("Cached tenant payload missing required fields")
    return _validate_policy_fields(
        expected_tenant_id=expected_tenant_id,
        raw_tenant_id=data["tenant_id"],
        raw_daily_budget=data["daily_budget_usd"],
        raw_per_request_cap=data["per_request_cap_usd"],
        raw_privacy_policy=data["privacy_policy"],
        raw_premium_share_cap=data["premium_share_cap"],
    )


def _policy_from_orm(row: Tenant, *, expected_tenant_id: str) -> _CachedTenantPolicy:
    return _validate_policy_fields(
        expected_tenant_id=expected_tenant_id,
        raw_tenant_id=getattr(row, "id", None),
        raw_daily_budget=getattr(row, "daily_budget_usd", None),
        raw_per_request_cap=getattr(row, "per_request_cap_usd", None),
        raw_privacy_policy=getattr(row, "privacy_policy", None),
        raw_premium_share_cap=getattr(row, "premium_share_cap", None),
    )


class RedisPostgresTenantLoader:
    """TenantLoader backed by Redis config cache and authoritative PostgreSQL Tenant rows.

    Cache invalidation and outage assumptions:
    - Static tenant policy fields (`daily_budget_usd`, `per_request_cap_usd`,
      `privacy_policy`, `premium_share_cap`) are cached in Redis under
      `tenant_cfg:{t:<encoded_tenant_id>}` with bounded TTL `cache_ttl_s`.
    - PostgreSQL updates to `tenants` may remain cached up to `cache_ttl_s` seconds unless
      the writer explicitly calls `invalidate(tenant_id)`.
    - `invalidate(tenant_id)` atomically deletes `tenant_cfg:{t:...}` and increments
      same-slot `tenant_cfg_ver:{t:...}`; cache backfill uses a Lua CAS check so an
      in-flight stale PG read cannot overwrite Redis after concurrent invalidation.
    - During a Redis outage (when Redis cache reads fail or Redis is omitted), a bounded
      in-process fallback cache (TTL `outage_fallback_ttl_s`, cleared by `invalidate()`)
      prevents repeated PostgreSQL lookups per hop on the same worker.
    - Live budget balance (`remaining_usd`) is NEVER cached statically: `load()` computes
      `max(0.0, daily_budget_usd - spend - held)` directly from Redis `spend` and `held`
      keys and fails closed to `0.0` whenever `held_suspect`, rebuild locks/buffers, or
      missing-`spend`-with-`settled_log` recovery conditions are present.
    """

    def __init__(
        self,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None = None,
        redis_client: Any | None = None,
        *,
        cache_ttl_s: int = 60,
        redis_timeout_s: float = 0.5,
        db_timeout_s: float = 2.0,
        outage_fallback_ttl_s: float = 15.0,
    ) -> None:
        if isinstance(cache_ttl_s, bool) or not isinstance(cache_ttl_s, int) or cache_ttl_s < 1:
            raise ValueError("cache_ttl_s must be a positive integer")
        if (
            isinstance(redis_timeout_s, bool)
            or not isinstance(redis_timeout_s, (int, float))
            or not math.isfinite(float(redis_timeout_s))
            or float(redis_timeout_s) <= 0.0
        ):
            raise ValueError("redis_timeout_s must be a finite positive number")
        if (
            isinstance(db_timeout_s, bool)
            or not isinstance(db_timeout_s, (int, float))
            or not math.isfinite(float(db_timeout_s))
            or float(db_timeout_s) <= 0.0
        ):
            raise ValueError("db_timeout_s must be a finite positive number")
        if (
            isinstance(outage_fallback_ttl_s, bool)
            or not isinstance(outage_fallback_ttl_s, (int, float))
            or not math.isfinite(float(outage_fallback_ttl_s))
            or float(outage_fallback_ttl_s) < 0.0
        ):
            raise ValueError("outage_fallback_ttl_s must be a finite non-negative number")

        self._session_factory = session_factory
        self._redis = redis_client
        self._cache_ttl_s = cache_ttl_s
        self._redis_timeout_s = float(redis_timeout_s)
        self._db_timeout_s = float(db_timeout_s)
        self._outage_fallback_ttl_s = float(outage_fallback_ttl_s)
        self._scripts: dict[str, Any] = {}
        self._fallback_lock = threading.Lock()
        self._fallback_cache: OrderedDict[str, tuple[_CachedTenantPolicy, float]] = OrderedDict()

    @staticmethod
    def cache_key(tenant_id: str) -> str:
        scope = _ScopeKeys.for_tenant(tenant_id)
        return f"tenant_cfg:{scope.slot_tag}"

    @staticmethod
    def version_key(tenant_id: str) -> str:
        scope = _ScopeKeys.for_tenant(tenant_id)
        return f"tenant_cfg_ver:{scope.slot_tag}"

    def _get_fallback_policy(self, tenant_id: str) -> _CachedTenantPolicy | None:
        if self._outage_fallback_ttl_s <= 0.0:
            return None
        now = time.monotonic()
        with self._fallback_lock:
            entry = self._fallback_cache.get(tenant_id)
            if entry is None:
                return None
            policy, exp = entry
            if exp <= now:
                self._fallback_cache.pop(tenant_id, None)
                return None
            self._fallback_cache.move_to_end(tenant_id)
            return policy

    def _set_fallback_policy(self, policy: _CachedTenantPolicy) -> None:
        if self._outage_fallback_ttl_s <= 0.0:
            return
        ttl = min(float(self._cache_ttl_s), self._outage_fallback_ttl_s)
        if ttl <= 0.0:
            return
        now = time.monotonic()
        with self._fallback_lock:
            if policy.tenant_id in self._fallback_cache:
                self._fallback_cache.move_to_end(policy.tenant_id)
            self._fallback_cache[policy.tenant_id] = (policy, now + ttl)
            while len(self._fallback_cache) > _MAX_FALLBACK_POLICIES:
                self._fallback_cache.popitem(last=False)

    def _clear_fallback_policy(self, tenant_id: str) -> None:
        with self._fallback_lock:
            self._fallback_cache.pop(tenant_id, None)

    def _get_lua_script(self, name: str, script_src: str) -> Any | None:
        if self._redis is None:
            return None
        script = self._scripts.get(name)
        if script is not None:
            return script
        register_fn = getattr(self._redis, "register_script", None)
        if not callable(register_fn):
            return None
        script = register_fn(script_src)
        self._scripts[name] = script
        return script

    async def invalidate(self, tenant_id: str) -> None:
        """Atomically delete cached tenant policy and bump invalidation version."""
        tid = _validate_tenant_id(tenant_id)
        self._clear_fallback_policy(tid)
        if self._redis is None:
            return

        key = self.cache_key(tid)
        ver_key = self.version_key(tid)
        ver_ttl = max(_DEFAULT_VER_KEY_MIN_TTL_S, self._cache_ttl_s * 10)
        try:
            script = self._get_lua_script("invalidate_cfg", _LUA_INVALIDATE_TENANT_CACHE)
            if script is not None:
                await asyncio.wait_for(
                    script(keys=[key, ver_key], args=[ver_ttl]),
                    timeout=self._redis_timeout_s,
                )
                return

            # Non-Lua test double fallback.
            await asyncio.wait_for(self._redis.delete(key), timeout=self._redis_timeout_s)
            incr_fn = getattr(self._redis, "incr", None)
            if callable(incr_fn):
                await asyncio.wait_for(incr_fn(ver_key), timeout=self._redis_timeout_s)
            else:
                raw_ver = await asyncio.wait_for(
                    self._redis.get(ver_key), timeout=self._redis_timeout_s
                )
                parsed = _parse_ver_token(raw_ver)
                next_ver = (int(parsed) if parsed else 0) + 1
                await asyncio.wait_for(
                    self._redis.set(ver_key, str(next_ver), ex=ver_ttl),
                    timeout=self._redis_timeout_s,
                )
        except (RedisError, TimeoutError, OSError):
            logger.warning("Failed to invalidate tenant cache tenant_id=%s", tid)

    async def _backfill_cache_cas(
        self, key: str, ver_key: str, expected_ver: str | None, policy: _CachedTenantPolicy
    ) -> None:
        if self._redis is None or expected_ver is None:
            return
        payload = policy.to_json()
        try:
            script = self._get_lua_script("backfill_cfg", _LUA_BACKFILL_TENANT_CACHE)
            if script is not None:
                applied = await asyncio.wait_for(
                    script(keys=[key, ver_key], args=[expected_ver, payload, self._cache_ttl_s]),
                    timeout=self._redis_timeout_s,
                )
                if int(applied) == 0:
                    TENANT_LOADER_EVENTS.labels(outcome="cache_backfill_aborted").inc()
                return

            # Non-Lua test double fallback.
            raw_cur = await asyncio.wait_for(
                self._redis.get(ver_key), timeout=self._redis_timeout_s
            )
            cur_ver = _parse_ver_token(raw_cur)
            if cur_ver is None or cur_ver != expected_ver:
                TENANT_LOADER_EVENTS.labels(outcome="cache_backfill_aborted").inc()
                return
            await asyncio.wait_for(
                self._redis.set(key, payload, ex=self._cache_ttl_s),
                timeout=self._redis_timeout_s,
            )
        except (RedisError, TimeoutError, OSError):
            logger.warning("Redis tenant cache backfill failed tenant_id=%s", policy.tenant_id)

    async def _load_policy(
        self, tenant_id: str, *, allow_outage_fallback: bool = False
    ) -> _CachedTenantPolicy:
        tid = _validate_tenant_id(tenant_id)
        key = self.cache_key(tid)
        ver_key = self.version_key(tid)

        expected_ver: str | None = None
        redis_cache_errored = False

        if self._redis is not None:
            try:
                raw_cached = await asyncio.wait_for(
                    self._redis.get(key), timeout=self._redis_timeout_s
                )
            except (RedisError, TimeoutError, OSError):
                TENANT_LOADER_EVENTS.labels(outcome="redis_cache_error").inc()
                logger.warning("Redis tenant cache lookup failed tenant_id=%s", tid)
                raw_cached = None
                redis_cache_errored = True

            if raw_cached is not None:
                try:
                    policy = _policy_from_cached_json(raw_cached, expected_tenant_id=tid)
                    TENANT_LOADER_EVENTS.labels(outcome="cache_hit").inc()
                    return policy
                except TenantDataError:
                    TENANT_LOADER_EVENTS.labels(outcome="cache_invalid").inc()
                    logger.warning("Ignored invalid cached tenant state tenant_id=%s", tid)
                    try:
                        await asyncio.wait_for(
                            self._redis.delete(key), timeout=self._redis_timeout_s
                        )
                    except (RedisError, TimeoutError, OSError):
                        pass

            if not redis_cache_errored:
                try:
                    raw_ver = await asyncio.wait_for(
                        self._redis.get(ver_key), timeout=self._redis_timeout_s
                    )
                    expected_ver = _parse_ver_token(raw_ver)
                except (RedisError, TimeoutError, OSError):
                    redis_cache_errored = True
                    expected_ver = None

        if allow_outage_fallback and (self._redis is None or redis_cache_errored):
            fallback = self._get_fallback_policy(tid)
            if fallback is not None:
                TENANT_LOADER_EVENTS.labels(outcome="outage_fallback_hit").inc()
                return fallback

        policy = await self._fetch_policy_from_db(tid)
        if allow_outage_fallback:
            self._set_fallback_policy(policy)

        if self._redis is not None and not redis_cache_errored:
            await self._backfill_cache_cas(key, ver_key, expected_ver, policy)

        return policy

    async def _fetch_policy_from_db(self, tenant_id: str) -> _CachedTenantPolicy:
        if self._session_factory is None:
            TENANT_LOADER_EVENTS.labels(outcome="db_error").inc()
            raise TenantLoaderError("No PostgreSQL session_factory configured")

        session_factory = self._session_factory

        async def _query() -> Tenant | None:
            async with session_factory() as session:
                stmt = select(Tenant).where(Tenant.id == tenant_id)
                result = await session.execute(stmt)
                return result.scalar_one_or_none()

        try:
            row = await asyncio.wait_for(_query(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            TENANT_LOADER_EVENTS.labels(outcome="db_timeout").inc()
            raise TenantLoaderError(f"PostgreSQL lookup timed out for tenant {tenant_id}") from exc
        except TenantLoaderError:
            raise
        except Exception as exc:
            TENANT_LOADER_EVENTS.labels(outcome="db_error").inc()
            raise TenantLoaderError(f"PostgreSQL lookup failed for tenant {tenant_id}") from exc

        if row is None:
            TENANT_LOADER_EVENTS.labels(outcome="not_found").inc()
            raise TenantNotFoundError(f"Tenant {tenant_id} not found")

        try:
            policy = _policy_from_orm(row, expected_tenant_id=tenant_id)
        except TenantDataError:
            TENANT_LOADER_EVENTS.labels(outcome="invalid_data").inc()
            raise

        TENANT_LOADER_EVENTS.labels(outcome="db_hit").inc()
        return policy

    async def _read_live_remaining_usd(self, policy: _CachedTenantPolicy) -> float:
        if self._redis is None:
            TENANT_LOADER_EVENTS.labels(outcome="redis_balance_unavailable").inc()
            return 0.0

        scope = _ScopeKeys.for_tenant(policy.tenant_id)
        day = format_utc_day()
        spend_key = scope.spend(day)
        held_key = scope.held
        suspect_key = scope.held_suspect
        lock_key = scope.spend_rebuild_lock(day)
        live_buf_key = scope.spend_live_buf(day)
        agg_live_buf_key = scope.spend_agg_live_buf(day)
        settled_log_key = scope.settled_log(day)
        settled_agg_log_key = scope.settled_agg_log(day)

        raw_spend: Any = None
        raw_held: Any = None

        try:
            script = self._get_lua_script("read_live_balance", _LUA_READ_LIVE_BALANCE)
            if script is not None:
                res = await asyncio.wait_for(
                    script(
                        keys=[
                            spend_key,
                            held_key,
                            suspect_key,
                            lock_key,
                            live_buf_key,
                            agg_live_buf_key,
                            settled_log_key,
                            settled_agg_log_key,
                        ],
                        args=[],
                    ),
                    timeout=self._redis_timeout_s,
                )
                if not isinstance(res, (list, tuple)) or len(res) < 2:
                    raise TenantDataError("Invalid Lua live balance response")
                ok_flag = int(res[0])
                if ok_flag != 1:
                    TENANT_LOADER_EVENTS.labels(outcome="redis_balance_fail_closed").inc()
                    return 0.0
                if len(res) != 3:
                    raise TenantDataError("Invalid Lua live balance payload")
                raw_spend, raw_held = res[1], res[2]
            else:
                string_keys = [spend_key, held_key, suspect_key, lock_key]
                mget_fn = getattr(self._redis, "mget", None)
                if callable(mget_fn):
                    raw_vals = await asyncio.wait_for(
                        mget_fn(string_keys), timeout=self._redis_timeout_s
                    )
                    if not isinstance(raw_vals, (list, tuple)) or len(raw_vals) != 4:
                        raise TenantDataError("Invalid Redis mget response")
                    raw_spend, raw_held, raw_suspect, raw_lock = raw_vals
                else:
                    raw_spend, raw_held, raw_suspect, raw_lock = await asyncio.wait_for(
                        asyncio.gather(
                            self._redis.get(spend_key),
                            self._redis.get(held_key),
                            self._redis.get(suspect_key),
                            self._redis.get(lock_key),
                        ),
                        timeout=self._redis_timeout_s,
                    )

                if raw_suspect is not None or raw_lock is not None:
                    TENANT_LOADER_EVENTS.labels(outcome="redis_balance_fail_closed").inc()
                    return 0.0

                hlen_fn = getattr(self._redis, "hlen", None)
                if callable(hlen_fn):
                    buf1, buf2 = await asyncio.wait_for(
                        asyncio.gather(hlen_fn(live_buf_key), hlen_fn(agg_live_buf_key)),
                        timeout=self._redis_timeout_s,
                    )
                    if int(buf1) > 0 or int(buf2) > 0:
                        TENANT_LOADER_EVENTS.labels(outcome="redis_balance_fail_closed").inc()
                        return 0.0

                if raw_spend is None:
                    exists_fn = getattr(self._redis, "exists", None)
                    if callable(exists_fn):
                        ex1, ex2 = await asyncio.wait_for(
                            asyncio.gather(
                                exists_fn(settled_log_key), exists_fn(settled_agg_log_key)
                            ),
                            timeout=self._redis_timeout_s,
                        )
                        if int(ex1) > 0 or int(ex2) > 0:
                            TENANT_LOADER_EVENTS.labels(outcome="redis_balance_fail_closed").inc()
                            return 0.0
                    elif callable(hlen_fn):
                        hl1, hl2 = await asyncio.wait_for(
                            asyncio.gather(
                                hlen_fn(settled_log_key), hlen_fn(settled_agg_log_key)
                            ),
                            timeout=self._redis_timeout_s,
                        )
                        if int(hl1) > 0 or int(hl2) > 0:
                            TENANT_LOADER_EVENTS.labels(outcome="redis_balance_fail_closed").inc()
                            return 0.0
        except (RedisError, TimeoutError, OSError, TenantDataError, ValueError, TypeError):
            TENANT_LOADER_EVENTS.labels(outcome="redis_balance_unavailable").inc()
            logger.warning("Redis live budget read failed tenant_id=%s", policy.tenant_id)
            return 0.0

        spend_micro = _parse_non_negative_micro(raw_spend)
        held_micro = _parse_non_negative_micro(raw_held)
        if spend_micro is None or held_micro is None:
            TENANT_LOADER_EVENTS.labels(outcome="redis_balance_corrupted").inc()
            logger.warning("Corrupted Redis spend/held counter tenant_id=%s", policy.tenant_id)
            return 0.0

        try:
            daily_micro = usd_to_micro(policy.daily_budget_usd)
        except ValueError:
            return 0.0
        remaining_micro = max(0, daily_micro - spend_micro - held_micro)
        return micro_to_usd(remaining_micro)

    async def load_limits(
        self, tenant_id: str, *, allow_outage_fallback: bool = True
    ) -> BudgetLimits:
        """Load validated daily and per-request BudgetLimits for a tenant."""
        policy = await self._load_policy(tenant_id, allow_outage_fallback=allow_outage_fallback)
        return BudgetLimits(
            daily_budget_usd=policy.daily_budget_usd,
            per_request_cap_usd=policy.per_request_cap_usd,
        )

    async def load(self, tenant_id: str) -> TenantState:
        """Load authoritative TenantState (cached/PG policy + live Redis balance)."""
        policy = await self._load_policy(tenant_id, allow_outage_fallback=False)
        remaining_usd = await self._read_live_remaining_usd(policy)
        return TenantState(
            tenant_id=policy.tenant_id,
            remaining_usd=remaining_usd,
            per_request_cap_usd=policy.per_request_cap_usd,
            premium_share_ok=policy.premium_share_cap > 0.0,
            privacy_policy=policy.privacy_policy,
        )


class SecurityGuard:
    """Composes M5.1 detection + M5.2 budget/velocity guards behind the frozen Guard contract."""

    def __init__(
        self,
        *,
        budget_guard: RedisBudgetGuard | None = None,
        injection_detector: InjectionDetector | None = None,
        abuse_detector: AbuseDetector | None = None,
        output_guard: OutputGuard | None = None,
        canary_registry: CanaryRegistry | None = None,
        velocity_store: RedisSpendVelocityStore | None = None,
        velocity_tracker: SpendVelocityTracker | None = None,
        tenant_loader: RedisPostgresTenantLoader | TenantLoader | None = None,
        limits_resolver: Callable[[str], Awaitable[BudgetLimits]] | None = None,
        rate_limiter: RedisRateLimiter | None = None,
        config_store: Any | None = None,
        security_config: SecurityConfig | None = None,
        enable_canaries: bool = True,
        default_model_locality: Literal["external", "local"] | None = None,
    ) -> None:
        if default_model_locality not in _VALID_LOCALITIES:
            raise ValueError("default_model_locality must be 'external', 'local', or None")
        if not isinstance(enable_canaries, bool):
            raise ValueError("enable_canaries must be a bool")

        self._budget_guard = (
            budget_guard if budget_guard is not None else RedisBudgetGuard(redis_client=None)
        )
        self._injection_detector = (
            injection_detector
            if injection_detector is not None
            else InjectionDetector(config=security_config)
        )
        self._abuse_detector = (
            abuse_detector
            if abuse_detector is not None
            else AbuseDetector(security_config=security_config)
        )
        self._output_guard = output_guard if output_guard is not None else OutputGuard()
        self._canary_registry = (
            canary_registry if canary_registry is not None else CanaryRegistry()
        )
        self._velocity_store = velocity_store
        self._velocity_tracker = (
            velocity_tracker if velocity_tracker is not None else SpendVelocityTracker()
        )
        self._tenant_loader = tenant_loader
        self._limits_resolver = limits_resolver
        self._rate_limiter = rate_limiter
        self._config_store = config_store
        self._security_config = security_config
        self._enable_canaries = enable_canaries
        self._default_model_locality = default_model_locality
        self._state_lock = threading.Lock()
        self._recent_outcomes: OrderedDict[tuple[str, int], SettlementOutcome] = OrderedDict()
        self._recent_velocity: OrderedDict[str, tuple[bool, float]] = OrderedDict()

    @property
    def rate_limiter(self) -> RedisRateLimiter | None:
        """Optional gateway-edge rate limiter reference (enforced outside Guard)."""
        return self._rate_limiter

    def _resolve_security_config(self) -> SecurityConfig:
        if self._config_store is not None:
            current = getattr(self._config_store, "current", None)
            policies = getattr(current, "policies", None)
            sec = getattr(policies, "security", None)
            if isinstance(sec, SecurityConfig):
                return sec
        return self._security_config if self._security_config is not None else SecurityConfig()

    def get_canary(self, request_id: str) -> str | None:
        """Return active canary token issued for request_id during screen(), if any."""
        return self._canary_registry.get(request_id)

    def pop_canary(self, request_id: str) -> str | None:
        """Remove and return active canary token for request_id, if present."""
        return self._canary_registry.pop(request_id)

    def last_settlement(self, request_id: str, hop: int) -> SettlementOutcome | None:
        """Inspect most recent bounded settlement outcome for (request_id, hop)."""
        with self._state_lock:
            return self._recent_outcomes.get((request_id, hop))

    def last_velocity_check(self, tenant_id: str) -> tuple[bool, float] | None:
        """Inspect most recent spend-velocity anomaly check result for tenant_id."""
        with self._state_lock:
            return self._recent_velocity.get(tenant_id)

    def _record_outcome(self, request_id: str, hop: int, outcome: SettlementOutcome) -> None:
        key = (request_id, hop)
        with self._state_lock:
            if key in self._recent_outcomes:
                self._recent_outcomes.move_to_end(key)
            self._recent_outcomes[key] = outcome
            while len(self._recent_outcomes) > _MAX_RECENT_OUTCOMES:
                self._recent_outcomes.popitem(last=False)

    def _record_velocity_status(self, tenant_id: str, status: tuple[bool, float]) -> None:
        with self._state_lock:
            if tenant_id in self._recent_velocity:
                self._recent_velocity.move_to_end(tenant_id)
            self._recent_velocity[tenant_id] = status
            while len(self._recent_velocity) > _MAX_RECENT_OUTCOMES:
                self._recent_velocity.popitem(last=False)

    async def screen(self, req: RouteRequest) -> RiskReport:
        """Run prompt-injection and abuse detection and return a RiskReport."""
        if not isinstance(req, RouteRequest):
            raise ValueError("req must be a RouteRequest")
        _validate_non_empty_id(req.request_id, field_name="req.request_id")
        _validate_non_empty_id(req.tenant_id, field_name="req.tenant_id")

        t0 = time.perf_counter()
        try:
            sec_cfg = self._resolve_security_config()
            if not sec_cfg.enabled:
                SECURITY_SCREEN_EVENTS.labels(action="allow").inc()
                return RiskReport(
                    injection_score=0.0,
                    abuse_score=0.0,
                    flags=[],
                    action="allow",
                )

            inj = self._injection_detector.assess(req, config=sec_cfg)
            abuse = self._abuse_detector.assess(req, security_config=sec_cfg)

            flags = list(dict.fromkeys([*inj.flags, *abuse.flags]))
            action: Literal["allow", "flag", "block"] = (
                inj.action
                if _ACTION_RANK[inj.action] >= _ACTION_RANK[abuse.action]
                else abuse.action
            )

            if self._enable_canaries and action != "block":
                self._canary_registry.issue(req.request_id)

            SECURITY_SCREEN_EVENTS.labels(action=action).inc()
            return RiskReport(
                injection_score=inj.score,
                abuse_score=abuse.score,
                flags=flags,
                action=action,
            )
        finally:
            GUARD_LATENCY_MS.labels(stage="screen").observe((time.perf_counter() - t0) * 1000.0)

    async def _resolve_limits(
        self, tenant_id: str, *, is_zero_cost: bool
    ) -> tuple[bool, BudgetLimits | None]:
        """Resolve per-tenant BudgetLimits if configured; fail closed on paid errors."""
        resolver = self._limits_resolver
        if resolver is None and isinstance(self._tenant_loader, RedisPostgresTenantLoader):
            resolver = self._tenant_loader.load_limits
        if resolver is None:
            return True, None

        try:
            limits = await resolver(tenant_id)
            return True, limits
        except (TenantNotFoundError, TenantDataError):
            logger.warning(
                "Reservation denied due to unknown or invalid tenant tenant_id=%s",
                tenant_id,
            )
            return False, None
        except Exception:
            if is_zero_cost:
                logger.warning(
                    "Allowing zero-cost reservation despite limits lookup failure tenant_id=%s",
                    tenant_id,
                )
                return True, None
            logger.warning(
                "Paid reservation failed closed on limits lookup tenant_id=%s",
                tenant_id,
            )
            return False, None

    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool:
        """Reserve worst-case micro-USD atomically; fail closed on paid Redis errors."""
        try:
            _validate_non_empty_id(tenant_id, field_name="tenant_id")
            _validate_non_empty_id(request_id, field_name="request_id")
            usd_micro = usd_to_micro(usd)
            encode_key_component(tenant_id)
            encode_key_component(request_id)
        except ValueError:
            return False
        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            return False

        is_zero_cost = usd_micro == 0
        ok_limits, limits = await self._resolve_limits(tenant_id, is_zero_cost=is_zero_cost)
        if not ok_limits:
            return False

        return await self._budget_guard.reserve(
            tenant_id,
            request_id,
            hop,
            usd,
            limits=limits,
        )

    async def _record_velocity(self, tenant_id: str, settled_usd: float) -> None:
        """Record spend velocity using Redis store when configured, else process-local EWMA.

        Outage behavior: `RedisSpendVelocityStore.record_and_check()` handles Redis errors
        internally and returns `(False, 0.0)` without raising, avoiding split-brain EWMA
        divergence between Redis and worker-local trackers during transient outages.
        """
        if settled_usd <= 0.0 or not math.isfinite(settled_usd):
            return

        if self._velocity_store is not None:
            try:
                is_anomaly, z_score = await self._velocity_store.record_and_check(
                    tenant_id, settled_usd
                )
            except ValueError:
                return
        else:
            try:
                is_anomaly, z_score = self._velocity_tracker.record_and_check(
                    tenant_id, settled_usd
                )
            except ValueError:
                return
            if is_anomaly:
                VELOCITY_ANOMALIES.inc()

        self._record_velocity_status(tenant_id, (is_anomaly, z_score))
        if is_anomaly:
            logger.warning(
                "Spend velocity anomaly detected tenant_id=%s z_score=%.3f",
                tenant_id,
                z_score,
            )

    async def settle(self, tenant_id: str, request_id: str, hop: int, actual_usd: float) -> None:
        """Settle a hop reservation idempotently and record spend velocity."""
        try:
            _validate_non_empty_id(tenant_id, field_name="tenant_id")
            _validate_non_empty_id(request_id, field_name="request_id")
            encode_key_component(tenant_id)
            encode_key_component(request_id)
        except ValueError:
            logger.warning("Ignoring settle with invalid tenant_id or request_id")
            return
        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            logger.warning("Ignoring settle with invalid hop=%r", hop)
            return

        # If tenant limits resolution fails, pass limits=None so Redis settlement still releases
        # holds and records actual spend; RedisBudgetGuard uses default $5.00 only for burn gauge.
        _, limits = await self._resolve_limits(tenant_id, is_zero_cost=True)

        outcome = await self._budget_guard.settle(
            tenant_id,
            request_id,
            hop,
            actual_usd,
            limits=limits,
        )
        self._record_outcome(request_id, hop, outcome)

        # Record spend velocity only once for genuine new settlements (avoid duplicate counting).
        if outcome.ok and outcome.status != "ALREADY_SETTLED" and outcome.settled_actual_usd > 0.0:
            await self._record_velocity(tenant_id, outcome.settled_actual_usd)

    def _resolve_model_locality(self, req: RouteRequest) -> Literal["external", "local"] | None:
        raw_locality = req.metadata.get("model_locality")
        if raw_locality == "external":
            return "external"
        if raw_locality == "local":
            return "local"
        if raw_locality is None:
            return self._default_model_locality
        # Treat any unrecognized locality metadata value conservatively as unknown (scans PII).
        return None

    async def check_output(self, req: RouteRequest, text: str) -> list[str]:
        """Scan model output for canary, system-prompt, secret, and PII leakage."""
        if not isinstance(req, RouteRequest):
            raise ValueError("req must be a RouteRequest")
        _validate_non_empty_id(req.request_id, field_name="req.request_id")
        _validate_non_empty_id(req.tenant_id, field_name="req.tenant_id")
        if not isinstance(text, str):
            raise ValueError("text must be a str")

        t0 = time.perf_counter()
        try:
            sec_cfg = self._resolve_security_config()
            if not sec_cfg.enabled:
                return []

            canary_token = self._canary_registry.get(req.request_id)
            model_locality = self._resolve_model_locality(req)
            return self._output_guard.check(
                req,
                text,
                canary_token=canary_token,
                model_locality=model_locality,
            )
        finally:
            GUARD_LATENCY_MS.labels(stage="output").observe((time.perf_counter() - t0) * 1000.0)
