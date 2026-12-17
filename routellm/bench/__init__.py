"""Module M4 full Section 17 benchmark suite, plotting, and drift simulation."""

from routellm.bench.dataset_builder import (
    build_section_17_dataset,
    load_full_benchmark_suite,
    verify_disjoint_from_labels,
    write_section_17_datasets,
)
from routellm.bench.drift_sim import DriftSimulationResult, run_drift_simulation
from routellm.bench.plotting import generate_benchmark_figures
from routellm.bench.runner import (
    TAU_SWEEP_VALUES,
    format_full_markdown_report,
    run_full_benchmark,
)
from routellm.bench.stats import (
    CategoryBreakdown,
    ConfidenceInterval,
    FullBenchmarkReport,
    SystemMetricsSummary,
    TauSweepPoint,
    bootstrap_ci,
    bootstrap_ratio_ci,
)
from routellm.bench.systems import (
    BenchmarkOutputCache,
    EightSystemSuite,
    SimulatedModelBackend,
    load_bench_config,
)

__all__ = [
    "BenchmarkOutputCache",
    "CategoryBreakdown",
    "ConfidenceInterval",
    "DriftSimulationResult",
    "EightSystemSuite",
    "FullBenchmarkReport",
    "SimulatedModelBackend",
    "SystemMetricsSummary",
    "TAU_SWEEP_VALUES",
    "TauSweepPoint",
    "bootstrap_ci",
    "bootstrap_ratio_ci",
    "build_section_17_dataset",
    "format_full_markdown_report",
    "generate_benchmark_figures",
    "load_bench_config",
    "load_full_benchmark_suite",
    "run_drift_simulation",
    "run_full_benchmark",
    "verify_disjoint_from_labels",
    "write_section_17_datasets",
]
