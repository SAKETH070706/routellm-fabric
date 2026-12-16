"""M6 dashboard adapter formatting M3 statistics and health payloads."""

from __future__ import annotations

from typing import Any

from routellm.analyzer.schemas import M3HealthResponse
from routellm.analyzer.statistics import M3Statistics


class M6DashboardAdapter:
    """Formats M3 telemetry and health info for M6 dashboard endpoints."""

    def __init__(self, stats: M3Statistics) -> None:
        self._stats = stats

    def build_dashboard_summary(
        self,
        exact_stats: dict[str, Any],
        semantic_stats: dict[str, Any],
        health: M3HealthResponse,
    ) -> dict[str, Any]:
        return {
            "module": "M3",
            "health": health.model_dump(),
            "stats": self._stats.snapshot(
                exact_stats=exact_stats,
                semantic_stats=semantic_stats,
            ),
        }
