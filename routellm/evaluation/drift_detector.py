"""EWMA drift detector with hysteresis for RouteLLM Module M4."""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

logger = logging.getLogger(__name__)


class DriftState(BaseModel):
    """Tracked EWMA quality state and degradation alarm for a model slice."""

    model_id: str
    task_class: str
    ewma: float
    baseline: float
    n_samples: int = 0
    degraded: bool = False


@runtime_checkable
class DegradationTarget(Protocol):
    """Minimal async interface required to propagate degraded status."""

    async def set_degraded(
        self,
        model_id: str,
        task_class: str,
        degraded: bool,
    ) -> None:
        """Persist or clear the degraded flag for (model_id, task_class)."""
        ...


class EWMADriftDetector:
    """Detect sudden model quality drops via EWMA with hysteresis recovery."""

    def __init__(
        self,
        capability_store: DegradationTarget | None = None,
        *,
        alpha: float = 0.2,
        drop_threshold: float = 0.15,
        recovery_threshold: float = 0.05,
        min_samples: int = 10,
        default_baseline: float = 0.85,
    ) -> None:
        """Configure EWMA smoothing, alarm/recovery hysteresis, and warmup count."""
        if not (0.0 < alpha <= 1.0):
            raise ValueError("alpha must lie in (0.0, 1.0]")
        if drop_threshold < 0.0 or recovery_threshold < 0.0:
            raise ValueError("thresholds must be non-negative")
        if recovery_threshold > drop_threshold:
            raise ValueError("recovery_threshold must not exceed drop_threshold")
        if min_samples < 1:
            raise ValueError("min_samples must be at least 1")
        if not (0.0 <= default_baseline <= 1.0):
            raise ValueError("default_baseline must lie in [0.0, 1.0]")

        self._capability_store = capability_store
        self._alpha = alpha
        self._drop_threshold = drop_threshold
        self._recovery_threshold = recovery_threshold
        self._min_samples = min_samples
        self._default_baseline = default_baseline
        self._states: dict[tuple[str, str], DriftState] = {}

    async def observe(
        self,
        model_id: str,
        task_class: str,
        success: bool,
        baseline: float | None = None,
    ) -> DriftState:
        """Update EWMA on observation, evaluate drift hysteresis, and notify store."""
        obs = 1.0 if success else 0.0
        key = (model_id, task_class)
        existing = self._states.get(key)

        if existing is None:
            active_baseline = baseline if baseline is not None else self._default_baseline
            ewma = self._alpha * obs + (1.0 - self._alpha) * active_baseline
            n_samples = 1
            prev_degraded = False
        else:
            active_baseline = baseline if baseline is not None else existing.baseline
            ewma = self._alpha * obs + (1.0 - self._alpha) * existing.ewma
            n_samples = existing.n_samples + 1
            prev_degraded = existing.degraded

        degraded = prev_degraded
        if n_samples >= self._min_samples:
            gap = active_baseline - ewma
            if not prev_degraded and gap >= self._drop_threshold:
                degraded = True
            elif prev_degraded and gap <= self._recovery_threshold:
                degraded = False

        updated = DriftState(
            model_id=model_id,
            task_class=task_class,
            ewma=ewma,
            baseline=active_baseline,
            n_samples=n_samples,
            degraded=degraded,
        )
        self._states[key] = updated

        if degraded != prev_degraded:
            if self._capability_store is not None:
                await self._capability_store.set_degraded(
                    model_id,
                    task_class,
                    degraded,
                )
            logger.warning(
                "drift_state_changed model_id=%s task_class=%s ewma=%.4f "
                "baseline=%.4f n_samples=%d degraded=%s",
                model_id,
                task_class,
                ewma,
                active_baseline,
                n_samples,
                degraded,
            )

        return updated.model_copy()

    def get_state(self, model_id: str, task_class: str) -> DriftState | None:
        """Return a defensive copy of the current DriftState, or None if unseen."""
        state = self._states.get((model_id, task_class))
        return state.model_copy() if state is not None else None
