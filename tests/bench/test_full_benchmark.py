"""Offline tests for Section 17.1 dataset, S1-S8 benchmark, CIs, PNGs, and drift sim."""

from __future__ import annotations

import importlib.util
from collections import Counter
from pathlib import Path

import pytest

from routellm.bench.dataset_builder import (
    load_full_benchmark_suite,
    verify_disjoint_from_labels,
)
from routellm.bench.drift_sim import run_drift_simulation
from routellm.bench.plotting import generate_benchmark_figures
from routellm.bench.runner import TAU_SWEEP_VALUES, run_full_benchmark
from routellm.bench.stats import bootstrap_ci, bootstrap_ratio_ci
from routellm.bench.systems import (
    BenchmarkOutputCache,
    CachedGeneration,
)
from routellm.evaluation.benchmark import BenchmarkItem


def test_section_17_dataset_counts_and_disjointness(tmp_path: Path) -> None:
    """data/bench/ holds 310 quality + 30 privacy + 30 hallucination items, all unique."""
    bench_dir = Path("data/bench")
    items = load_full_benchmark_suite(bench_dir)
    assert len(items) == 370

    counts = Counter(item.category for item in items)
    assert counts["qa_simple"] == 60
    assert counts["summarize"] == 40
    assert counts["extract"] == 50
    assert counts["math"] == 50
    assert counts["mcq"] == 50
    assert counts["code"] == 30
    assert counts["planning_design"] == 30
    assert counts["privacy"] == 30
    assert counts["hallucination"] == 30

    quality_total = sum(
        counts[cat]
        for cat in (
            "qa_simple",
            "summarize",
            "extract",
            "math",
            "mcq",
            "code",
            "planning_design",
        )
    )
    assert quality_total == 310

    # Disjointness check passes with empty/missing labels and fails on overlap.
    empty_labels = tmp_path / "prompts.jsonl"
    empty_labels.write_text("", encoding="utf-8")
    verify_disjoint_from_labels(items, empty_labels)

    overlapping_labels = tmp_path / "overlap.jsonl"
    overlapping_labels.write_text(
        f'{{"prompt": "{items[0].prompt}"}}\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="overlaps"):
        verify_disjoint_from_labels(items, overlapping_labels)


def test_bootstrap_ci_1000_resamples_and_output_cache() -> None:
    """Bootstrap CIs return ordered bounds and output cache avoids repeat work."""
    ci = bootstrap_ci([1.0] * 80 + [0.0] * 20, n_resamples=1000, seed=42)
    assert ci.mean == pytest.approx(0.8)
    assert 0.65 <= ci.lower <= ci.mean <= ci.upper <= 0.92

    ratio_ci = bootstrap_ratio_ci(
        [1.0] * 90 + [0.0] * 10,
        [1.0] * 95 + [0.0] * 5,
        n_resamples=1000,
        seed=42,
    )
    assert ratio_ci.lower <= ratio_ci.mean <= ratio_ci.upper

    cache = BenchmarkOutputCache()
    assert cache.get("ext-small", "hello") is None
    assert cache.misses == 1

    gen = CachedGeneration(
        model_id="ext-small",
        response_text="ok",
        cost_usd=0.0001,
        latency_ms=20.0,
        input_tokens=4,
        output_tokens=2,
    )
    cache.put("ext-small", "hello", gen)
    hit = cache.get("ext-small", "hello")
    assert hit == gen
    assert cache.hits == 1


@pytest.mark.asyncio
async def test_full_benchmark_8_systems_tau_sweep_and_figures(tmp_path: Path) -> None:
    """Full 370-item S1-S8 run builds CIs, tau sweep 0.50-0.95, and PNG figures."""
    report = await run_full_benchmark(
        n_bootstrap=1000,
        seed=42,
        output_dir=tmp_path,
    )

    assert report.dataset_size == 370
    assert report.n_bootstrap == 1000
    assert len(report.config_hash) == 16
    assert [s.system_id for s in report.systems] == [
        "S1",
        "S2",
        "S3",
        "S4",
        "S5",
        "S6",
        "S7",
        "S8",
    ]

    by_id = {s.system_id: s for s in report.systems}
    # S8 retains high quality with zero privacy violations and significant savings vs S3.
    assert by_id["S8"].privacy_violations == 0
    assert by_id["S8"].savings_vs_s3_pct > 25.0
    assert by_id["S8"].pass_rate > by_id["S1"].pass_rate
    assert by_id["S8"].is_pareto_optimal is True
    # S4 random-tier mixes tiers so it differs from S2 always-medium.
    assert by_id["S4"].total_cost_usd != by_id["S2"].total_cost_usd

    assert tuple(pt.tau for pt in report.tau_sweep) == TAU_SWEEP_VALUES
    assert len(report.tau_sweep) == 10
    assert report.tau_sweep[0].tau == 0.50
    assert report.tau_sweep[-1].tau == 0.95

    assert (tmp_path / "report.md").exists()
    assert (tmp_path / "report.json").exists()
    for png_name in ("pareto_tau_sweep.png", "systems_comparison.png"):
        png_bytes = (tmp_path / png_name).read_bytes()
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")


def test_png_fallback_without_matplotlib(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fallback pure-Python PNG writer produces valid PNGs when matplotlib is absent."""
    import asyncio

    subset: list[BenchmarkItem] = load_full_benchmark_suite(Path("data/bench"))[:12]
    report = asyncio.run(run_full_benchmark(items=subset, n_bootstrap=50))

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    paths = generate_benchmark_figures(report, tmp_path / "fallback_figs")
    assert len(paths) == 2
    for path in paths:
        assert path.exists()
        assert path.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.asyncio
async def test_mock_drift_simulation_detects_within_60_and_shifts_routing() -> None:
    """Degrading mock ext-small mid-run triggers drift <= 60 outcomes and shifts traffic."""
    res = await run_drift_simulation(
        target_model_id="ext-small",
        warmup_requests=20,
        degraded_requests=55,
        seed=42,
    )

    assert res.degraded_flag_final is True
    assert res.detection_delay is not None
    assert 1 <= res.detection_delay <= 60
    assert res.pre_drift_target_share >= 0.8
    assert res.post_drift_target_share < res.pre_drift_target_share
