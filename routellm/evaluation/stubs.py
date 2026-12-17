"""Deterministic Day 1 stubs for RouteLLM Module M4 using frozen contracts-v1."""

from __future__ import annotations

from routellm.contracts.models import (
    AnalysisResult,
    CapabilityStore,
    Evaluator,
    GateResult,
    ProviderResult,
    RouteRequest,
)


class StubCapabilityStore:
    """Deterministic Day 1 stub implementing the CapabilityStore protocol."""

    async def q_hat(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
    ) -> tuple[float, int]:
        """Return a fixed baseline estimate (0.85) with sample count 10."""
        _ = (model_id, task_class, bucket)
        return (0.85, 10)

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        """Always report that the model is healthy (not degraded)."""
        _ = (model_id, task_class)
        return False

    async def update(
        self,
        model_id: str,
        task_class: str,
        bucket: str,
        success: bool,
        weight: float = 1.0,
    ) -> None:
        """No-op update so stub outputs remain deterministic across calls."""
        _ = (model_id, task_class, bucket, success, weight)


class StubEvaluator:
    """Deterministic Day 1 stub implementing the Evaluator protocol."""

    async def gate(
        self,
        req: RouteRequest,
        analysis: AnalysisResult,
        result: ProviderResult,
        q_hat: float,
    ) -> GateResult:
        """Always accept the provider result with confidence equal to q_hat."""
        _ = (req, analysis, result)
        clamped = max(0.0, min(1.0, q_hat))
        return GateResult(accept=True, confidence=clamped, reasons=[])


__all__ = [
    "AnalysisResult",
    "CapabilityStore",
    "Evaluator",
    "GateResult",
    "ProviderResult",
    "RouteRequest",
    "StubCapabilityStore",
    "StubEvaluator",
]
