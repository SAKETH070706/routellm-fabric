"""Per-model circuit breaker and latency EWMA tracker (Section 6.5 & 8.2)."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from prometheus_client import Counter, Gauge

from routellm.contracts.models import ErrorCode
from routellm.gateway.config import BreakerConfig

PROVIDER_CALLS = Counter(
    "routellm_providers_calls_total",
    "Total provider calls by model and outcome",
    ["model_id", "outcome"],
)
BREAKER_OPEN_GAUGE = Gauge(
    "routellm_providers_breaker_open",
    "1 if circuit breaker is open else 0",
    ["model_id"],
)


@dataclass
class _ModelState:
    state: str = "closed"  # closed | open | half_open
    opened_at: float = 0.0
    consecutive_failures: int = 0
    probe_successes: int = 0
    probe_in_flight: bool = False
    window: deque[bool] = field(default_factory=lambda: deque(maxlen=20))
    latency_ewma_ms: float = 0.0
    ttft_ewma_ms: float = 0.0
    has_stats: bool = False


class CircuitBreaker:
    """Circuit breaker with optional Redis state sync and in-memory fallback."""

    def __init__(
        self,
        config: BreakerConfig | None = None,
        redis_client: Any | None = None,
    ) -> None:
        self._cfg = config or BreakerConfig()
        self._redis = redis_client
        self._states: dict[str, _ModelState] = {}

    def _get_state(self, model_id: str) -> _ModelState:
        if model_id not in self._states:
            self._states[model_id] = _ModelState(window=deque(maxlen=self._cfg.window))
        return self._states[model_id]

    async def allow_request(self, model_id: str) -> bool:
        st = self._get_state(model_id)
        await self._pull_redis(model_id, st)
        if st.state == "closed":
            return True
        if st.state == "open":
            if time.monotonic() - st.opened_at >= self._cfg.open_s:
                st.state = "half_open"
                st.probe_successes = 0
                st.probe_in_flight = True
                await self._sync_redis(model_id, st)
                return True
            return False
        # half_open: allow a single probe at a time
        if st.probe_in_flight:
            return False
        st.probe_in_flight = True
        return True

    async def record_success(
        self, model_id: str, latency_ms: int, ttft_ms: int | None = None
    ) -> None:
        st = self._get_state(model_id)
        st.consecutive_failures = 0
        st.probe_in_flight = False
        st.window.append(True)
        self._update_ewma(st, latency_ms, ttft_ms)
        PROVIDER_CALLS.labels(model_id=model_id, outcome="ok").inc()

        if st.state == "half_open":
            st.probe_successes += 1
            if st.probe_successes >= self._cfg.probe_successes:
                st.state = "closed"
                st.probe_successes = 0
        BREAKER_OPEN_GAUGE.labels(model_id=model_id).set(1.0 if st.state == "open" else 0.0)
        await self._sync_redis(model_id, st)

    async def record_failure(self, model_id: str, error: ErrorCode, latency_ms: int = 0) -> None:
        st = self._get_state(model_id)
        st.probe_in_flight = False
        # RATE_LIMITED has lower breaker weight (do not count as consecutive failure)
        if error != ErrorCode.RATE_LIMITED:
            st.consecutive_failures += 1
            st.window.append(False)
        if latency_ms > 0:
            self._update_ewma(st, latency_ms, None)
        PROVIDER_CALLS.labels(model_id=model_id, outcome=error.value).inc()

        if st.state == "half_open":
            st.state = "open"
            st.opened_at = time.monotonic()
            st.probe_successes = 0
        else:
            n_calls = len(st.window)
            err_rate = (sum(1 for ok in st.window if not ok) / n_calls) if n_calls else 0.0
            if st.consecutive_failures >= self._cfg.consecutive_failures or (
                n_calls >= self._cfg.min_calls and err_rate >= self._cfg.error_rate
            ):
                st.state = "open"
                st.opened_at = time.monotonic()
        BREAKER_OPEN_GAUGE.labels(model_id=model_id).set(1.0 if st.state == "open" else 0.0)
        await self._sync_redis(model_id, st)

    def _update_ewma(self, st: _ModelState, latency_ms: int, ttft_ms: int | None) -> None:
        alpha = 0.2
        if not st.has_stats:
            st.latency_ewma_ms = float(latency_ms)
            st.ttft_ewma_ms = float(ttft_ms if ttft_ms is not None else latency_ms)
            st.has_stats = True
        else:
            st.latency_ewma_ms = alpha * latency_ms + (1.0 - alpha) * st.latency_ewma_ms
            if ttft_ms is not None:
                st.ttft_ewma_ms = alpha * ttft_ms + (1.0 - alpha) * st.ttft_ewma_ms

    async def _pull_redis(self, model_id: str, st: _ModelState) -> None:
        if self._redis is None:
            return
        try:
            raw = await self._redis.hgetall(f"brk:{model_id}")
            if raw and "state" in raw:
                r_state = raw["state"]
                if isinstance(r_state, bytes):
                    r_state = r_state.decode("utf-8")
                if r_state in ("closed", "open", "half_open"):
                    st.state = str(r_state)
        except Exception:
            return

    async def _sync_redis(self, model_id: str, st: _ModelState) -> None:
        if self._redis is None:
            return
        try:
            await self._redis.hset(
                f"brk:{model_id}",
                mapping={
                    "state": st.state,
                    "consecutive_failures": str(st.consecutive_failures),
                    "opened_at": str(st.opened_at),
                },
            )
            await self._redis.hset(
                f"stat:{model_id}",
                mapping={
                    "latency_ewma_ms": f"{st.latency_ewma_ms:.2f}",
                    "ttft_ewma_ms": f"{st.ttft_ewma_ms:.2f}",
                },
            )
        except Exception:
            # Never crash provider execution on Redis telemetry sync
            return

    async def get_health(self, model_id: str) -> dict[str, Any]:
        st = self._get_state(model_id)
        await self._pull_redis(model_id, st)
        if st.state == "open" and time.monotonic() - st.opened_at >= self._cfg.open_s:
            st.state = "half_open"
            st.probe_successes = 0
        n_calls = len(st.window)
        err_rate = (sum(1 for ok in st.window if not ok) / n_calls) if n_calls else 0.0
        result: dict[str, Any] = {
            "model_id": model_id,
            "breaker_state": st.state,
            "error_rate": round(err_rate, 4),
            "consecutive_failures": st.consecutive_failures,
        }
        if st.has_stats:
            result["latency_p50_ms"] = int(st.latency_ewma_ms)
            result["latency_p95_ms"] = int(st.latency_ewma_ms * 1.5)
        return result
