"""Thread-safe M3 statistics tracker for monitoring and M6 dashboard exposure."""

from __future__ import annotations

import threading
from collections import Counter
from typing import Any


class M3Statistics:
    """Tracks M3 analysis, privacy, tool, cache, and provider execution metrics."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total_analyses = 0
        self._total_processed = 0
        self._complexity_counts: Counter[str] = Counter()
        self._intent_counts: Counter[str] = Counter()
        self._privacy_counts: Counter[str] = Counter()
        self._pii_redactions = 0
        self._tool_executions: Counter[str] = Counter()
        self._mock_responses = 0
        self._provider_responses = 0
        self._m4_feedback_events = 0
        self._latency_sum_ms = 0.0

    def record_analysis(
        self,
        complexity: str,
        intent: str,
        privacy_class: str,
        pii_detected: bool,
        latency_ms: float,
    ) -> None:
        with self._lock:
            self._total_analyses += 1
            self._complexity_counts[complexity] += 1
            self._intent_counts[intent] += 1
            self._privacy_counts[privacy_class] += 1
            if pii_detected:
                self._pii_redactions += 1
            self._latency_sum_ms += latency_ms

    def record_process(
        self,
        tools_used: list[str],
        is_mock: bool,
        cache_hit: bool,
    ) -> None:
        with self._lock:
            self._total_processed += 1
            for tool in tools_used:
                self._tool_executions[tool] += 1
            if not cache_hit:
                if is_mock:
                    self._mock_responses += 1
                else:
                    self._provider_responses += 1

    def record_feedback(self) -> None:
        with self._lock:
            self._m4_feedback_events += 1

    def snapshot(
        self,
        exact_stats: dict[str, Any] | None = None,
        semantic_stats: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            avg_lat = (
                round(self._latency_sum_ms / self._total_analyses, 3)
                if self._total_analyses
                else 0.0
            )
            return {
                "total_analyses": self._total_analyses,
                "total_processed": self._total_processed,
                "avg_analysis_latency_ms": avg_lat,
                "complexity_distribution": dict(self._complexity_counts),
                "intent_distribution": dict(self._intent_counts),
                "privacy_distribution": dict(self._privacy_counts),
                "pii_redactions": self._pii_redactions,
                "tool_executions": dict(self._tool_executions),
                "mock_responses": self._mock_responses,
                "provider_responses": self._provider_responses,
                "m4_feedback_events": self._m4_feedback_events,
                "exact_cache": exact_stats or {},
                "semantic_cache": semantic_stats or {},
            }
