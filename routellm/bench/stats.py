"""Bootstrap confidence intervals, percentiles, and Section 17.3 benchmark models."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from pydantic import BaseModel


class ConfidenceInterval(BaseModel):
    """Mean and 95% bootstrap confidence interval bounds."""

    mean: float
    lower: float
    upper: float


class SystemMetricsSummary(BaseModel):
    """Section 17.3 metrics and 95% bootstrap CIs for a benchmarked system."""

    system_id: str
    system_name: str
    total_items: int
    total_cost_usd: float
    savings_vs_s3_pct: float
    net_savings_after_overhead_pct: float
    pass_rate: float
    pass_rate_ci: ConfidenceInterval
    avg_score: float
    avg_score_ci: ConfidenceInterval
    quality_retention: float
    quality_retention_ci: ConfidenceInterval
    p50_latency_ms: float
    p95_latency_ms: float
    escalation_rate: float
    fallback_rate: float
    privacy_violations: int
    gate_overhead_ms: float
    judge_cost_usd: float
    is_pareto_optimal: bool = False


class TauSweepPoint(BaseModel):
    """Single operating point from sweeping quality threshold tau in [0.50, 0.95]."""

    tau: float
    total_cost_usd: float
    pass_rate: float
    quality_retention: float
    savings_vs_s3_pct: float
    p95_latency_ms: float
    is_pareto_optimal: bool = False


class CategoryBreakdown(BaseModel):
    """Per-category pass rate, score, and cost for one system."""

    system_id: str
    category: str
    count: int
    pass_rate: float
    avg_score: float
    total_cost_usd: float


class FullBenchmarkReport(BaseModel):
    """Complete Section 17 benchmark audit report."""

    config_hash: str
    dataset_size: int
    split: str
    n_bootstrap: int
    seed: int
    baseline_system: str
    systems: list[SystemMetricsSummary]
    tau_sweep: list[TauSweepPoint]
    category_breakdown: list[CategoryBreakdown]


def bootstrap_ci(
    values: Sequence[float],
    *,
    n_resamples: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> ConfidenceInterval:
    """Compute percentile bootstrap CI for the sample mean."""
    n = len(values)
    if n == 0:
        return ConfidenceInterval(mean=0.0, lower=0.0, upper=0.0)

    point_mean = sum(values) / n
    if n == 1 or n_resamples <= 0:
        return ConfidenceInterval(mean=point_mean, lower=point_mean, upper=point_mean)

    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(n_resamples):
        total = 0.0
        for _ in range(n):
            total += values[rng.randrange(n)]
        means.append(total / n)

    means.sort()
    low_idx = max(0, int(math.floor((alpha / 2.0) * (n_resamples - 1))))
    high_idx = min(
        n_resamples - 1,
        int(math.ceil((1.0 - alpha / 2.0) * (n_resamples - 1))),
    )
    return ConfidenceInterval(
        mean=point_mean,
        lower=means[low_idx],
        upper=means[high_idx],
    )


def bootstrap_ratio_ci(
    numerator: Sequence[float],
    denominator: Sequence[float],
    *,
    n_resamples: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> ConfidenceInterval:
    """Compute paired bootstrap CI for mean(numerator) / mean(denominator)."""
    n = len(numerator)
    if n == 0 or len(denominator) != n:
        return ConfidenceInterval(mean=0.0, lower=0.0, upper=0.0)

    den_mean = sum(denominator) / n
    num_mean = sum(numerator) / n
    point_ratio = (num_mean / den_mean) if den_mean > 0.0 else 0.0
    if n == 1 or n_resamples <= 0 or den_mean <= 0.0:
        return ConfidenceInterval(mean=point_ratio, lower=point_ratio, upper=point_ratio)

    rng = random.Random(seed)
    ratios: list[float] = []
    for _ in range(n_resamples):
        num_sum = 0.0
        den_sum = 0.0
        for _ in range(n):
            idx = rng.randrange(n)
            num_sum += numerator[idx]
            den_sum += denominator[idx]
        if den_sum > 0.0:
            ratios.append(num_sum / den_sum)
        else:
            ratios.append(0.0)

    ratios.sort()
    low_idx = max(0, int(math.floor((alpha / 2.0) * (n_resamples - 1))))
    high_idx = min(
        n_resamples - 1,
        int(math.ceil((1.0 - alpha / 2.0) * (n_resamples - 1))),
    )
    return ConfidenceInterval(
        mean=point_ratio,
        lower=ratios[low_idx],
        upper=ratios[high_idx],
    )


def percentile(values: Sequence[float], pct: float) -> float:
    """Compute linear-interpolated percentile in [0, 100]."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return float(ordered[lo])
    frac = rank - lo
    return float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac)
