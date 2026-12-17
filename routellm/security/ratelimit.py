"""Atomic Redis Lua rate limiter, concurrency lease manager, and velocity store (M5.2)."""

from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from prometheus_client import Counter
from redis.exceptions import RedisError

from routellm.security.budget import GUARD_LATENCY_MS, encode_key_component

logger = logging.getLogger(__name__)

RATELIMIT_EVENTS = Counter(
    "routellm_security_ratelimit_events_total",
    "Total rate-limit and concurrency decisions by outcome",
    ["outcome"],
)
VELOCITY_ANOMALIES = Counter(
    "routellm_security_velocity_anomalies_total",
    "Total spend-velocity anomalies detected",
)

_MAX_EST_TOKENS = 1_000_000_000
_MAX_RATE_LIMIT = 1_000_000_000

_LUA_RATE_LIMIT_CONSUME = """
-- KEYS: [1:rl_req, 2:rl_tok]
-- ARGV: [1:now_ts, 2:rpm_cap, 3:tpm_cap, 4:est_tokens]
local function parse_finite_nonneg(raw)
    if raw == false or raw == nil then return nil end
    local n = tonumber(raw)
    if n == nil or n < 0 or n ~= n or n == math.huge then return nil end
    return n
end

local now = parse_finite_nonneg(ARGV[1])
local rpm = parse_finite_nonneg(ARGV[2])
local tpm = parse_finite_nonneg(ARGV[3])
local need_tok = parse_finite_nonneg(ARGV[4])
if now == nil or rpm == nil or rpm < 1 or rpm ~= math.floor(rpm) or rpm > 1000000000
   or tpm == nil or tpm < 1 or tpm ~= math.floor(tpm) or tpm > 1000000000
   or need_tok == nil or need_tok ~= math.floor(need_tok) or need_tok > 1000000000 then
    return {0, 1, 0, 0, "INVALID_INPUT"}
end

local req_t_raw = redis.call("HGET", KEYS[1], "tokens")
local req_ts_raw = redis.call("HGET", KEYS[1], "ts")
local tok_t_raw = redis.call("HGET", KEYS[2], "tokens")
local tok_ts_raw = redis.call("HGET", KEYS[2], "ts")

local req_t = (req_t_raw == false) and rpm or parse_finite_nonneg(req_t_raw)
local req_ts = (req_ts_raw == false) and now or parse_finite_nonneg(req_ts_raw)
local tok_t = (tok_t_raw == false) and tpm or parse_finite_nonneg(tok_t_raw)
local tok_ts = (tok_ts_raw == false) and now or parse_finite_nonneg(tok_ts_raw)
if req_t == nil or req_ts == nil or tok_t == nil or tok_ts == nil then
    return {0, 1, 0, 0, "CORRUPTED_STATE"}
end

local new_req = math.min(rpm, req_t + math.max(0, now - req_ts) * (rpm / 60.0))
local new_tok = math.min(tpm, tok_t + math.max(0, now - tok_ts) * (tpm / 60.0))
local next_req_ts = math.max(req_ts, now)
local next_tok_ts = math.max(tok_ts, now)

if new_req < 1.0 then
    redis.call("HSET", KEYS[1], "tokens", new_req, "ts", next_req_ts)
    redis.call("EXPIRE", KEYS[1], 3600)
    redis.call("HSET", KEYS[2], "tokens", new_tok, "ts", next_tok_ts)
    redis.call("EXPIRE", KEYS[2], 3600)
    local retry = math.max(1, math.ceil((1.0 - new_req) / (rpm / 60.0)))
    return {0, retry, math.floor(new_req), math.floor(new_tok), "RPM_EXCEEDED"}
end

if need_tok > tpm or new_tok < need_tok then
    redis.call("HSET", KEYS[1], "tokens", new_req, "ts", next_req_ts)
    redis.call("EXPIRE", KEYS[1], 3600)
    redis.call("HSET", KEYS[2], "tokens", new_tok, "ts", next_tok_ts)
    redis.call("EXPIRE", KEYS[2], 3600)
    local retry = (need_tok > tpm) and 60 or math.max(
        1, math.ceil((need_tok - new_tok) / (tpm / 60.0))
    )
    return {0, retry, math.floor(new_req), math.floor(new_tok), "TPM_EXCEEDED"}
end

local rem_req = new_req - 1.0
local rem_tok = new_tok - need_tok
redis.call("HSET", KEYS[1], "tokens", rem_req, "ts", next_req_ts)
redis.call("EXPIRE", KEYS[1], 3600)
redis.call("HSET", KEYS[2], "tokens", rem_tok, "ts", next_tok_ts)
redis.call("EXPIRE", KEYS[2], 3600)
return {1, 0, math.floor(rem_req), math.floor(rem_tok), "OK"}
"""

_LUA_CONC_ACQUIRE = """
-- KEYS: [1:conc_k]
-- ARGV: [1:lease_id, 2:now_ts, 3:lease_exp_ts, 4:max_conc, 5:ttl_s]
local lease_id = ARGV[1]
local now = tonumber(ARGV[2])
local exp_ts = tonumber(ARGV[3])
local max_conc = tonumber(ARGV[4])
local ttl_s = tonumber(ARGV[5])
if lease_id == nil or lease_id == "" or now == nil or now < 0 or now ~= now
   or exp_ts == nil or exp_ts <= now or exp_ts ~= exp_ts
   or max_conc == nil or max_conc < 1 or max_conc ~= math.floor(max_conc)
   or ttl_s == nil or ttl_s < 1 then
    return {0, 1, 0, "INVALID_INPUT"}
end

redis.call("ZREMRANGEBYSCORE", KEYS[1], "-inf", now)
local active = redis.call("ZCARD", KEYS[1])
local existing = redis.call("ZSCORE", KEYS[1], lease_id)
if existing == false and active >= max_conc then
    return {0, 1, active, "CONCURRENCY_EXCEEDED"}
end

redis.call("ZADD", KEYS[1], exp_ts, lease_id)
redis.call("EXPIRE", KEYS[1], ttl_s)
return {1, 0, redis.call("ZCARD", KEYS[1]), "OK"}
"""

_LUA_CONC_RENEW = """
-- KEYS: [1:conc_k]
-- ARGV: [1:lease_id, 2:now_ts, 3:lease_exp_ts, 4:ttl_s]
local lease_id = ARGV[1]
local now = tonumber(ARGV[2])
local exp_ts = tonumber(ARGV[3])
local ttl_s = tonumber(ARGV[4])
if lease_id == nil or lease_id == "" or now == nil or now < 0 or now ~= now
   or exp_ts == nil or exp_ts <= now or ttl_s == nil or ttl_s < 1 then
    return {0, "INVALID_INPUT"}
end

redis.call("ZREMRANGEBYSCORE", KEYS[1], "-inf", now)
if redis.call("ZSCORE", KEYS[1], lease_id) == false then
    return {0, "LEASE_EXPIRED"}
end
redis.call("ZADD", KEYS[1], exp_ts, lease_id)
redis.call("EXPIRE", KEYS[1], ttl_s)
return {1, "RENEWED"}
"""

_LUA_VELOCITY_RECORD = """
-- KEYS: [1:velocity_k]
-- ARGV: [1:spend_usd, 2:alpha, 3:min_samples, 4:z_threshold, 5:min_std]
local val = tonumber(ARGV[1])
local alpha = tonumber(ARGV[2])
local min_samples = tonumber(ARGV[3])
local z_thresh = tonumber(ARGV[4])
local min_std = tonumber(ARGV[5])
if val == nil or val < 0 or val ~= val or val == math.huge
   or alpha == nil or alpha <= 0 or alpha >= 1
   or min_samples == nil or min_samples < 1
   or z_thresh == nil or z_thresh <= 0
   or min_std == nil or min_std <= 0 then
    return {0, "0", "INVALID_INPUT"}
end

local n_raw = redis.call("HGET", KEYS[1], "n")
if n_raw == false then
    redis.call("HSET", KEYS[1], "n", 1, "mean", val, "var", 0)
    redis.call("EXPIRE", KEYS[1], 604800)
    return {0, "0", "COLD_START"}
end

local function is_finite_num(x)
    return x ~= nil and x == x and x ~= math.huge and x ~= -math.huge
end

local n = tonumber(n_raw)
local mean = tonumber(redis.call("HGET", KEYS[1], "mean"))
local var = tonumber(redis.call("HGET", KEYS[1], "var"))
if not is_finite_num(n) or not is_finite_num(mean) or not is_finite_num(var)
   or n < 0 or n ~= math.floor(n) or var < 0 then
    return {0, "0", "CORRUPTED_STATE"}
end

local prev_std = math.max(math.sqrt(math.max(var, 0)), min_std)
local z = (val - mean) / prev_std
local anomaly = (n >= min_samples and z > z_thresh) and 1 or 0

local delta = val - mean
local new_mean = mean + alpha * delta
local new_var = (1.0 - alpha) * (var + alpha * delta * delta)
redis.call("HSET", KEYS[1], "n", n + 1, "mean", new_mean, "var", new_var)
redis.call("EXPIRE", KEYS[1], 604800)
return {anomaly, string.format("%.6f", z), "OK"}
"""


def _decode_str(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    return str(raw)


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    """Decision returned by RedisRateLimiter checks."""

    allowed: bool
    retry_after_s: int = 0
    remaining_requests: int = 0
    remaining_tokens: int = 0
    reason: str | None = None
    lease_id: str | None = None


class RedisRateLimiter:
    """Atomic Redis Lua RPM/TPM token buckets and renewable concurrency leases."""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        redis_timeout_s: float = 1.0,
        concurrency_lease_s: int = 300,
    ) -> None:
        if isinstance(redis_timeout_s, bool) or redis_timeout_s <= 0.0:
            raise ValueError("redis_timeout_s must be positive")
        if isinstance(concurrency_lease_s, bool) or concurrency_lease_s < 1:
            raise ValueError("concurrency_lease_s must be a positive integer")
        self._redis = redis_client
        self._redis_timeout_s = float(redis_timeout_s)
        self._concurrency_lease_s = concurrency_lease_s
        self._scripts: dict[str, Any] = {}

    async def _run_lua(self, name: str, script_src: str, keys: list[str], args: list[Any]) -> Any:
        assert self._redis is not None
        script = self._scripts.get(name)
        if script is None:
            script = self._redis.register_script(script_src)
            self._scripts[name] = script
        return await asyncio.wait_for(
            script(keys=keys, args=args), timeout=self._redis_timeout_s
        )

    def _key_tag(self, key_id: str) -> str:
        return f"{{k:{encode_key_component(key_id)}}}"

    async def check_and_consume(
        self,
        key_id: str,
        *,
        est_tokens: int,
        rpm_limit: int,
        tpm_limit: int,
        now_ts: float | None = None,
    ) -> RateLimitResult:
        """Atomically check and consume RPM and TPM token buckets (fails closed if Redis down)."""
        t0 = time.perf_counter()
        if isinstance(est_tokens, bool) or not isinstance(est_tokens, int) or est_tokens < 0:
            raise ValueError("est_tokens must be a non-negative integer")
        if est_tokens > _MAX_EST_TOKENS:
            raise ValueError("est_tokens exceeds bound")
        if (
            isinstance(rpm_limit, bool)
            or not isinstance(rpm_limit, int)
            or rpm_limit < 1
            or rpm_limit > _MAX_RATE_LIMIT
        ):
            raise ValueError("rpm_limit must be an integer in [1, _MAX_RATE_LIMIT]")
        if (
            isinstance(tpm_limit, bool)
            or not isinstance(tpm_limit, int)
            or tpm_limit < 1
            or tpm_limit > _MAX_RATE_LIMIT
        ):
            raise ValueError("tpm_limit must be an integer in [1, _MAX_RATE_LIMIT]")

        tag = self._key_tag(key_id)
        if self._redis is None:
            RATELIMIT_EVENTS.labels(outcome="redis_unavailable").inc()
            return RateLimitResult(allowed=False, retry_after_s=1, reason="REDIS_UNAVAILABLE")

        if isinstance(now_ts, bool) or (
            now_ts is not None and not isinstance(now_ts, (int, float))
        ):
            raise ValueError("now_ts must be finite and non-negative")
        now = float(now_ts if now_ts is not None else time.time())
        if not math.isfinite(now) or now < 0.0:
            raise ValueError("now_ts must be finite and non-negative")

        try:
            res = await self._run_lua(
                "rl_consume",
                _LUA_RATE_LIMIT_CONSUME,
                [f"rl:{tag}:req", f"rl:{tag}:tok"],
                [now, rpm_limit, tpm_limit, est_tokens],
            )
            allowed = int(res[0]) == 1
            retry_after = int(res[1])
            rem_req = int(res[2])
            rem_tok = int(res[3])
            reason = _decode_str(res[4])
            RATELIMIT_EVENTS.labels(outcome=reason.lower()).inc()
            return RateLimitResult(
                allowed=allowed,
                retry_after_s=retry_after,
                remaining_requests=rem_req,
                remaining_tokens=rem_tok,
                reason=None if allowed else reason,
            )
        except (RedisError, TimeoutError, OSError):
            logger.warning("Rate limiter failed closed due to Redis error")
            RATELIMIT_EVENTS.labels(outcome="redis_unavailable").inc()
            return RateLimitResult(allowed=False, retry_after_s=1, reason="REDIS_UNAVAILABLE")
        finally:
            GUARD_LATENCY_MS.labels(stage="ratelimit").observe((time.perf_counter() - t0) * 1000.0)

    async def acquire_concurrency(
        self,
        key_id: str,
        request_id: str,
        *,
        max_concurrency: int,
        lease_s: int | None = None,
        now_ts: float | None = None,
    ) -> RateLimitResult:
        """Acquire a lease-owned concurrency slot for key_id (fails closed if Redis down)."""
        if (
            isinstance(max_concurrency, bool)
            or not isinstance(max_concurrency, int)
            or max_concurrency < 1
        ):
            raise ValueError("max_concurrency must be a positive integer")
        eff_lease = self._concurrency_lease_s if lease_s is None else lease_s
        if isinstance(eff_lease, bool) or not isinstance(eff_lease, int) or eff_lease < 1:
            raise ValueError("lease_s must be a positive integer")

        tag = self._key_tag(key_id)
        enc_req = encode_key_component(request_id)
        if self._redis is None:
            RATELIMIT_EVENTS.labels(outcome="redis_unavailable").inc()
            return RateLimitResult(allowed=False, retry_after_s=1, reason="REDIS_UNAVAILABLE")

        if isinstance(now_ts, bool) or (
            now_ts is not None and not isinstance(now_ts, (int, float))
        ):
            raise ValueError("now_ts must be finite and non-negative")
        now = float(now_ts if now_ts is not None else time.time())
        if not math.isfinite(now) or now < 0.0:
            raise ValueError("now_ts must be finite and non-negative")

        lease_id = f"{enc_req}:{uuid.uuid4().hex[:12]}"
        exp_ts = now + eff_lease
        ttl_s = max(3600, eff_lease * 2)
        try:
            res = await self._run_lua(
                "conc_acquire",
                _LUA_CONC_ACQUIRE,
                [f"conc:{tag}"],
                [lease_id, now, exp_ts, max_concurrency, ttl_s],
            )
            allowed = int(res[0]) == 1
            retry_after = int(res[1])
            reason = _decode_str(res[3])
            RATELIMIT_EVENTS.labels(outcome=reason.lower()).inc()
            return RateLimitResult(
                allowed=allowed,
                retry_after_s=retry_after,
                reason=None if allowed else reason,
                lease_id=lease_id if allowed else None,
            )
        except (RedisError, TimeoutError, OSError):
            RATELIMIT_EVENTS.labels(outcome="redis_unavailable").inc()
            return RateLimitResult(allowed=False, retry_after_s=1, reason="REDIS_UNAVAILABLE")

    async def renew_concurrency(
        self,
        key_id: str,
        lease_id: str,
        *,
        lease_s: int | None = None,
        now_ts: float | None = None,
    ) -> bool:
        """Extend an active concurrency lease if still owned; never recreates expired slots."""
        if isinstance(now_ts, bool) or (
            now_ts is not None and not isinstance(now_ts, (int, float))
        ):
            raise ValueError("now_ts must be finite and non-negative")
        now = float(now_ts if now_ts is not None else time.time())
        if not math.isfinite(now) or now < 0.0:
            raise ValueError("now_ts must be finite and non-negative")
        eff_lease = self._concurrency_lease_s if lease_s is None else lease_s
        if isinstance(eff_lease, bool) or not isinstance(eff_lease, int) or eff_lease < 1:
            raise ValueError("lease_s must be a positive integer")
        if self._redis is None or not lease_id:
            return False
        tag = self._key_tag(key_id)
        try:
            res = await self._run_lua(
                "conc_renew",
                _LUA_CONC_RENEW,
                [f"conc:{tag}"],
                [lease_id, now, now + eff_lease, max(3600, eff_lease * 2)],
            )
            return int(res[0]) == 1
        except (RedisError, TimeoutError, OSError):
            return False

    async def release_concurrency(self, key_id: str, lease_id: str | None) -> None:
        """Idempotently release an owned concurrency lease without raising on cleanup."""
        if self._redis is None or not lease_id:
            return
        tag = self._key_tag(key_id)
        try:
            await asyncio.wait_for(
                self._redis.zrem(f"conc:{tag}", lease_id),
                timeout=self._redis_timeout_s,
            )
        except (RedisError, TimeoutError, OSError):
            return

    @asynccontextmanager
    async def concurrency_slot(
        self,
        key_id: str,
        request_id: str,
        *,
        max_concurrency: int,
        lease_s: int | None = None,
        now_ts: float | None = None,
    ) -> AsyncIterator[RateLimitResult]:
        """Acquire a concurrency lease and guarantee idempotent release in finally."""
        res = await self.acquire_concurrency(
            key_id,
            request_id,
            max_concurrency=max_concurrency,
            lease_s=lease_s,
            now_ts=now_ts,
        )
        try:
            yield res
        finally:
            if res.allowed and res.lease_id is not None:
                await self.release_concurrency(key_id, res.lease_id)


class RedisSpendVelocityStore:
    """Cross-worker Redis EWMA + z-score spend-velocity anomaly tracker."""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        alpha: float = 0.2,
        min_samples: int = 5,
        z_threshold: float = 3.0,
        min_std: float = 1e-4,
        redis_timeout_s: float = 1.0,
    ) -> None:
        if (
            isinstance(alpha, bool)
            or not isinstance(alpha, (int, float))
            or not math.isfinite(float(alpha))
            or not 0.0 < float(alpha) < 1.0
        ):
            raise ValueError("alpha must be finite and strictly between 0 and 1")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
            raise ValueError("min_samples must be a positive integer")
        if (
            isinstance(z_threshold, bool)
            or not isinstance(z_threshold, (int, float))
            or not math.isfinite(float(z_threshold))
            or float(z_threshold) <= 0.0
        ):
            raise ValueError("z_threshold must be positive and finite")
        if (
            isinstance(min_std, bool)
            or not isinstance(min_std, (int, float))
            or not math.isfinite(float(min_std))
            or float(min_std) <= 0.0
        ):
            raise ValueError("min_std must be positive and finite")
        if isinstance(redis_timeout_s, bool) or redis_timeout_s <= 0.0:
            raise ValueError("redis_timeout_s must be positive")

        self._redis = redis_client
        self._alpha = float(alpha)
        self._min_samples = min_samples
        self._z_threshold = float(z_threshold)
        self._min_std = float(min_std)
        self._redis_timeout_s = float(redis_timeout_s)
        self._script: Any | None = None

    async def record_and_check(self, key_id: str, spend_usd: float) -> tuple[bool, float]:
        """Score spend_usd against prior Redis EWMA baseline, then update state."""
        if isinstance(spend_usd, bool) or not isinstance(spend_usd, (int, float)):
            raise ValueError("spend_usd must be finite and non-negative")
        val = float(spend_usd)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("spend_usd must be finite and non-negative")

        tag = f"{{k:{encode_key_component(key_id)}}}"
        if self._redis is None:
            return False, 0.0

        try:
            if self._script is None:
                self._script = self._redis.register_script(_LUA_VELOCITY_RECORD)
            res = await asyncio.wait_for(
                self._script(
                    keys=[f"velocity:{tag}"],
                    args=[
                        val,
                        self._alpha,
                        self._min_samples,
                        self._z_threshold,
                        self._min_std,
                    ],
                ),
                timeout=self._redis_timeout_s,
            )
            anomaly = int(res[0]) == 1
            z_score = float(_decode_str(res[1]))
            if anomaly:
                VELOCITY_ANOMALIES.inc()
            return anomaly, z_score
        except (RedisError, TimeoutError, OSError, ValueError):
            return False, 0.0


__all__ = [
    "RATELIMIT_EVENTS",
    "RateLimitResult",
    "RedisRateLimiter",
    "RedisSpendVelocityStore",
    "VELOCITY_ANOMALIES",
]
