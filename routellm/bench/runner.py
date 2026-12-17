"""Full Section 17 benchmark runner (S1-S8, 1000-resample CIs, tau sweep, reports)."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from pathlib import Path

from routellm.bench.dataset_builder import load_full_benchmark_suite
from routellm.bench.plotting import generate_benchmark_figures
from routellm.bench.scorers import grade_benchmark_item
from routellm.bench.stats import (
    CategoryBreakdown,
    FullBenchmarkReport,
    SystemMetricsSummary,
    TauSweepPoint,
    bootstrap_ci,
    bootstrap_ratio_ci,
    percentile,
)
from routellm.bench.systems import (
    BenchmarkOutputCache,
    EightSystemSuite,
    LoadedBenchConfig,
    SimulatedModelBackend,
    SystemOutcome,
    load_bench_config,
)
from routellm.evaluation.benchmark import BenchmarkItem
from routellm.evaluation.llm_judge import AsyncLLMJudge
from routellm.evaluation.objective_scorers import ObjectiveScoreResult

TAU_SWEEP_VALUES: tuple[float, ...] = tuple(round(0.50 + 0.05 * idx, 2) for idx in range(10))


class _GradeCache:
    """Deterministic per-(item_id, response_hash, privacy_violation) score cache."""

    def __init__(self) -> None:
        self._store: dict[tuple[str, str, bool], ObjectiveScoreResult] = {}

    async def grade(
        self,
        item: BenchmarkItem,
        response_text: str,
        *,
        privacy_violation: bool = False,
        llm_judge: AsyncLLMJudge | None = None,
    ) -> ObjectiveScoreResult:
        resp_hash = hashlib.sha256(response_text.encode("utf-8")).hexdigest()[:16]
        key = (item.item_id, resp_hash, privacy_violation)
        cached = self._store.get(key)
        if cached is not None:
            return cached
        result = await grade_benchmark_item(
            item,
            response_text,
            privacy_violation=privacy_violation,
            llm_judge=llm_judge,
        )
        self._store[key] = result
        return result


def _mark_pareto_systems(summaries: list[SystemMetricsSummary]) -> list[SystemMetricsSummary]:
    """Mark systems not strictly dominated on (total_cost_usd, pass_rate)."""
    pareto_ids: set[str] = set()
    for candidate in summaries:
        dominated = any(
            other.total_cost_usd <= candidate.total_cost_usd
            and other.pass_rate >= candidate.pass_rate
            and (
                other.total_cost_usd < candidate.total_cost_usd
                or other.pass_rate > candidate.pass_rate
            )
            for other in summaries
        )
        if not dominated:
            pareto_ids.add(candidate.system_id)
    return [
        s.model_copy(update={"is_pareto_optimal": s.system_id in pareto_ids}) for s in summaries
    ]


def _mark_pareto_tau(points: list[TauSweepPoint]) -> list[TauSweepPoint]:
    """Mark tau operating points not strictly dominated on (total_cost_usd, pass_rate)."""
    pareto_taus: set[float] = set()
    for candidate in points:
        dominated = any(
            other.total_cost_usd <= candidate.total_cost_usd
            and other.pass_rate >= candidate.pass_rate
            and (
                other.total_cost_usd < candidate.total_cost_usd
                or other.pass_rate > candidate.pass_rate
            )
            for other in points
        )
        if not dominated:
            pareto_taus.add(candidate.tau)
    return [p.model_copy(update={"is_pareto_optimal": p.tau in pareto_taus}) for p in points]


async def run_full_benchmark(
    items: list[BenchmarkItem] | None = None,
    *,
    models_path: Path = Path("config/models.yaml"),
    policies_path: Path = Path("config/policies.yaml"),
    bench_dir: Path = Path("data/bench"),
    split: str = "all",
    n_bootstrap: int = 1000,
    seed: int = 42,
    output_dir: Path | None = None,
    llm_judge: AsyncLLMJudge | None = None,
) -> FullBenchmarkReport:
    """Execute S1-S8 + tau sweep (0.50-0.95) with 1,000-resample bootstrap CIs."""
    config: LoadedBenchConfig = load_bench_config(models_path, policies_path)
    loaded_items = items if items is not None else load_full_benchmark_suite(bench_dir)
    if split in {"tune", "test"}:
        active_items = [it for it in loaded_items if it.split == split]
    else:
        active_items = list(loaded_items)

    output_cache = BenchmarkOutputCache()
    grade_cache = _GradeCache()
    backend = SimulatedModelBackend(config, output_cache, seed=seed)
    suite = EightSystemSuite(config, backend, seed=seed)

    outcomes_by_system: dict[str, list[SystemOutcome]] = {}
    for sys_id in ("S1", "S2", "S3", "S4", "S5", "S6", "S7"):
        sys_outcomes: list[SystemOutcome] = []
        for item in active_items:
            gen, escalated, fallback_used, cache_hit = suite.run_static_system(sys_id, item)
            scored = await grade_cache.grade(
                item,
                gen.response_text,
                privacy_violation=gen.privacy_violation,
                llm_judge=llm_judge,
            )
            sys_outcomes.append(
                SystemOutcome(
                    item_id=item.item_id,
                    system_id=sys_id,
                    system_name=suite.SYSTEM_LABELS[sys_id],
                    category=item.category or item.task_class,
                    model_id=gen.model_id,
                    scorer=scored.scorer,
                    passed=scored.passed,
                    score=scored.score,
                    cost_usd=gen.cost_usd,
                    latency_ms=gen.latency_ms,
                    escalated=escalated,
                    fallback_used=fallback_used,
                    privacy_violation=gen.privacy_violation,
                    cache_hit=cache_hit,
                )
            )
        outcomes_by_system[sys_id] = sys_outcomes

    # S8: RouteLLM v1 + online learning, SyncGate, and fallback.
    s8_store, s8_gate = suite.create_s8_state()
    s8_outcomes: list[SystemOutcome] = []
    for item in active_items:
        gen, escalated, fallback_used, gate_ms, cache_hit = await suite.run_s8_item(
            item, s8_store, s8_gate
        )
        scored = await grade_cache.grade(
            item,
            gen.response_text,
            privacy_violation=gen.privacy_violation,
            llm_judge=llm_judge,
        )
        await s8_store.update(
            gen.model_id,
            item.task_class,
            item.bucket,
            success=scored.passed,
            weight=1.0,
        )
        s8_outcomes.append(
            SystemOutcome(
                item_id=item.item_id,
                system_id="S8",
                system_name=suite.SYSTEM_LABELS["S8"],
                category=item.category or item.task_class,
                model_id=gen.model_id,
                scorer=scored.scorer,
                passed=scored.passed,
                score=scored.score,
                cost_usd=gen.cost_usd,
                latency_ms=gen.latency_ms,
                escalated=escalated,
                fallback_used=fallback_used,
                privacy_violation=gen.privacy_violation,
                gate_overhead_ms=gate_ms,
                cache_hit=cache_hit,
            )
        )
    outcomes_by_system["S8"] = s8_outcomes

    s3_outcomes = outcomes_by_system["S3"]
    s3_pass_vec = [1.0 if o.passed else 0.0 for o in s3_outcomes]
    s3_total_cost = sum(o.cost_usd for o in s3_outcomes)
    s3_pass_rate = (sum(s3_pass_vec) / len(s3_pass_vec)) if s3_pass_vec else 0.0

    raw_summaries: list[SystemMetricsSummary] = []
    category_breakdown: list[CategoryBreakdown] = []

    for sys_id in ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8"):
        sys_out = outcomes_by_system[sys_id]
        n = len(sys_out)
        pass_vec = [1.0 if o.passed else 0.0 for o in sys_out]
        score_vec = [o.score for o in sys_out]
        latencies = [o.latency_ms for o in sys_out]

        total_cost = sum(o.cost_usd for o in sys_out)
        judge_cost = sum(o.judge_cost_usd for o in sys_out)
        gate_ms_total = sum(o.gate_overhead_ms for o in sys_out)

        savings_pct = (
            ((s3_total_cost - total_cost) / s3_total_cost) * 100.0 if s3_total_cost > 0 else 0.0
        )
        net_savings_pct = (
            ((s3_total_cost - (total_cost + judge_cost)) / s3_total_cost) * 100.0
            if s3_total_cost > 0
            else 0.0
        )

        pass_ci = bootstrap_ci(pass_vec, n_resamples=n_bootstrap, seed=seed)
        score_ci = bootstrap_ci(score_vec, n_resamples=n_bootstrap, seed=seed + 1)
        retention_ci = bootstrap_ratio_ci(
            pass_vec, s3_pass_vec, n_resamples=n_bootstrap, seed=seed + 2
        )

        raw_summaries.append(
            SystemMetricsSummary(
                system_id=sys_id,
                system_name=suite.SYSTEM_LABELS[sys_id],
                total_items=n,
                total_cost_usd=round(total_cost, 6),
                savings_vs_s3_pct=round(savings_pct, 2),
                net_savings_after_overhead_pct=round(net_savings_pct, 2),
                pass_rate=round(pass_ci.mean, 4),
                pass_rate_ci=pass_ci,
                avg_score=round(score_ci.mean, 4),
                avg_score_ci=score_ci,
                quality_retention=round(retention_ci.mean, 4),
                quality_retention_ci=retention_ci,
                p50_latency_ms=round(percentile(latencies, 50.0), 2),
                p95_latency_ms=round(percentile(latencies, 95.0), 2),
                escalation_rate=round(
                    (sum(1 for o in sys_out if o.escalated) / n) if n else 0.0, 4
                ),
                fallback_rate=round(
                    (sum(1 for o in sys_out if o.fallback_used) / n) if n else 0.0, 4
                ),
                privacy_violations=sum(1 for o in sys_out if o.privacy_violation),
                gate_overhead_ms=round(gate_ms_total, 3),
                judge_cost_usd=round(judge_cost, 6),
            )
        )

        by_cat: dict[str, list[SystemOutcome]] = defaultdict(list)
        for o in sys_out:
            by_cat[o.category].append(o)
        for cat, cat_outcomes in sorted(by_cat.items()):
            cn = len(cat_outcomes)
            category_breakdown.append(
                CategoryBreakdown(
                    system_id=sys_id,
                    category=cat,
                    count=cn,
                    pass_rate=round(sum(1 for c in cat_outcomes if c.passed) / cn, 4),
                    avg_score=round(sum(c.score for c in cat_outcomes) / cn, 4),
                    total_cost_usd=round(sum(c.cost_usd for c in cat_outcomes), 6),
                )
            )

    summaries = _mark_pareto_systems(raw_summaries)

    # Tau Pareto sweep from 0.50 to 0.95 in 0.05 steps using S8.
    sweep_points: list[TauSweepPoint] = []
    for tau in TAU_SWEEP_VALUES:
        tau_store, tau_gate = suite.create_s8_state()
        tau_costs: list[float] = []
        tau_passes: list[float] = []
        tau_latencies: list[float] = []
        for item in active_items:
            gen, _, _, _, _ = await suite.run_s8_item(item, tau_store, tau_gate, tau=tau)
            scored = await grade_cache.grade(
                item,
                gen.response_text,
                privacy_violation=gen.privacy_violation,
                llm_judge=llm_judge,
            )
            await tau_store.update(
                gen.model_id,
                item.task_class,
                item.bucket,
                success=scored.passed,
                weight=1.0,
            )
            tau_costs.append(gen.cost_usd)
            tau_passes.append(1.0 if scored.passed else 0.0)
            tau_latencies.append(gen.latency_ms)

        t_cost = sum(tau_costs)
        t_pass = (sum(tau_passes) / len(tau_passes)) if tau_passes else 0.0
        t_ret = (t_pass / s3_pass_rate) if s3_pass_rate > 0 else 0.0
        t_sav = ((s3_total_cost - t_cost) / s3_total_cost) * 100.0 if s3_total_cost > 0 else 0.0
        sweep_points.append(
            TauSweepPoint(
                tau=tau,
                total_cost_usd=round(t_cost, 6),
                pass_rate=round(t_pass, 4),
                quality_retention=round(t_ret, 4),
                savings_vs_s3_pct=round(t_sav, 2),
                p95_latency_ms=round(percentile(tau_latencies, 95.0), 2),
            )
        )

    tau_sweep = _mark_pareto_tau(sweep_points)
    report = FullBenchmarkReport(
        config_hash=config.config_hash,
        dataset_size=len(active_items),
        split=split,
        n_bootstrap=n_bootstrap,
        seed=seed,
        baseline_system="S3",
        systems=summaries,
        tau_sweep=tau_sweep,
        category_breakdown=category_breakdown,
    )

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "report.md").write_text(
            format_full_markdown_report(report),
            encoding="utf-8",
        )
        (output_dir / "report.json").write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )
        generate_benchmark_figures(report, output_dir)

    return report


def format_full_markdown_report(report: FullBenchmarkReport) -> str:
    """Render Section 17 Markdown audit report with 95% CIs and tau sweep."""
    lines = [
        f"# RouteLLM Fabric Benchmark Audit Report (config_hash={report.config_hash})",
        "",
        f"- **Dataset size:** {report.dataset_size} items (split: `{report.split}`)",
        f"- **Bootstrap resamples:** {report.n_bootstrap} (95% CI, seed={report.seed})",
        f"- **Reference baseline:** `{report.baseline_system}`",
        "",
        "## 8-System Comparison (S1-S8)",
        "",
        "| System | Pass Rate (95% CI) | Retention | Total Cost ($) | Savings vs S3 | "
        "p50 / p95 (ms) | Fallback | Privacy Violations | Pareto |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for s in report.systems:
        ci_str = (
            f"{s.pass_rate * 100:.1f}% "
            f"[{s.pass_rate_ci.lower * 100:.1f}%, {s.pass_rate_ci.upper * 100:.1f}%]"
        )
        lines.append(
            f"| {s.system_name} | {ci_str} | {s.quality_retention * 100:.1f}% "
            f"| ${s.total_cost_usd:.5f} | {s.savings_vs_s3_pct:.1f}% "
            f"| {s.p50_latency_ms:.0f} / {s.p95_latency_ms:.0f} "
            f"| {s.fallback_rate * 100:.1f}% | {s.privacy_violations} "
            f"| {'Yes' if s.is_pareto_optimal else 'No'} |"
        )

    lines.extend(
        [
            "",
            "## Tau Pareto Sweep (0.50-0.95)",
            "",
            "| tau | Pass Rate (%) | Retention (%) | Total Cost ($) | Savings vs S3 (%) | Pareto |",
            "| ---: | ---: | ---: | ---: | ---: | :---: |",
        ]
    )
    for pt in report.tau_sweep:
        lines.append(
            f"| {pt.tau:.2f} | {pt.pass_rate * 100:.1f}% | {pt.quality_retention * 100:.1f}% "
            f"| ${pt.total_cost_usd:.5f} | {pt.savings_vs_s3_pct:.1f}% "
            f"| {'Yes' if pt.is_pareto_optimal else 'No'} |"
        )

    return "\n".join(lines)


if __name__ == "__main__":
    import asyncio

    async def _cli() -> None:
        out_dir = Path("data/bench/reports")
        rep = await run_full_benchmark(output_dir=out_dir)
        print(format_full_markdown_report(rep))
        print(json.dumps({"config_hash": rep.config_hash, "output_dir": str(out_dir)}))

    asyncio.run(_cli())
