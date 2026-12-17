"""Offline tests for the Pareto cost-vs-quality benchmark runner and report."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from routellm.evaluation.benchmark import (
    BenchmarkItem,
    BenchmarkRunner,
    BenchmarkStrategy,
    ParetoReport,
    StrategyResponse,
    StrategySummary,
    compute_pareto_frontier,
    format_markdown_report,
    load_benchmark_items,
)
from routellm.evaluation.llm_judge import AsyncLLMJudge

_SAMPLE_PATH = Path(__file__).resolve().parents[2] / "data" / "bench" / "sample_prompts.jsonl"

_CORRECT_RESPONSES: dict[str, str] = {
    "bench-math-1": "18 * 24 = 432\n#### 432",
    "bench-math-2": "3 * 4 + 2 = 14\n#### 14",
    "bench-mcq-1": "The answer is B.",
    "bench-mcq-2": "The answer is C.",
    "bench-json-1": '{"city": "Tokyo", "country": "Japan"}',
    "bench-code-1": "```python\ndef is_even(n: int) -> bool:\n    return n % 2 == 0\n```",
}


class _AlwaysCheapStrategy:
    """Cheap small model: succeeds on easy MCQ/JSON, fails harder math/code."""

    @property
    def name(self) -> str:
        return "always_cheap"

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        if item.task_class in {"mcq", "json"}:
            text = _CORRECT_RESPONSES[item.item_id]
        else:
            text = "incorrect cheap answer"
        return StrategyResponse(
            model_id="cheap-mini",
            response_text=text,
            cost_usd=0.001,
            latency_ms=40.0,
        )


class _AlwaysExpensiveStrategy:
    """Expensive frontier model: gets 100% right at high cost and latency."""

    @property
    def name(self) -> str:
        return "always_expensive"

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        return StrategyResponse(
            model_id="frontier-pro",
            response_text=_CORRECT_RESPONSES[item.item_id],
            cost_usd=0.010,
            latency_ms=250.0,
        )


class _RouteLLMStrategy:
    """Smart router: uses cheap model for MCQ/JSON and frontier model for math/code."""

    @property
    def name(self) -> str:
        return "routellm"

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        if item.task_class in {"mcq", "json"}:
            return StrategyResponse(
                model_id="cheap-mini",
                response_text=_CORRECT_RESPONSES[item.item_id],
                cost_usd=0.001,
                latency_ms=40.0,
            )
        return StrategyResponse(
            model_id="frontier-pro",
            response_text=_CORRECT_RESPONSES[item.item_id],
            cost_usd=0.010,
            latency_ms=250.0,
        )


class _DominatedBloatedStrategy:
    """Strictly dominated: higher cost/latency than routellm and lower pass rate."""

    @property
    def name(self) -> str:
        return "bloated_legacy"

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        text = (
            "wrong answer" if item.item_id == "bench-code-1" else _CORRECT_RESPONSES[item.item_id]
        )
        return StrategyResponse(
            model_id="legacy-xl",
            response_text=text,
            cost_usd=0.015,
            latency_ms=400.0,
        )


class _FakeJudgeClient:
    """Offline judge client for verifying open-ended benchmark item fallback."""

    async def complete(self, system_prompt: str, user_prompt: str) -> str:
        _ = (system_prompt, user_prompt)
        return '{"score": 5, "passed": true, "reason_code": "SOLID_DESIGN"}'


def test_load_benchmark_items_from_sample_jsonl() -> None:
    """load_benchmark_items loads and validates all 6 items from sample_prompts.jsonl."""
    items = load_benchmark_items(_SAMPLE_PATH)
    assert len(items) == 6
    assert {item.task_class for item in items} == {"math", "mcq", "json", "code"}
    assert items[0].item_id == "bench-math-1"


def test_compute_pareto_frontier_filters_dominated_strategies() -> None:
    """compute_pareto_frontier keeps only non-dominated cost/quality tradeoffs."""
    summaries = [
        StrategySummary(
            strategy_name="cheap",
            total_items=6,
            pass_rate=0.5,
            avg_score=0.5,
            total_cost_usd=0.006,
            avg_cost_usd=0.001,
            avg_latency_ms=40.0,
        ),
        StrategySummary(
            strategy_name="routellm",
            total_items=6,
            pass_rate=1.0,
            avg_score=1.0,
            total_cost_usd=0.033,
            avg_cost_usd=0.0055,
            avg_latency_ms=145.0,
        ),
        StrategySummary(
            strategy_name="expensive",
            total_items=6,
            pass_rate=1.0,
            avg_score=1.0,
            total_cost_usd=0.060,
            avg_cost_usd=0.010,
            avg_latency_ms=250.0,
        ),
        StrategySummary(
            strategy_name="dominated",
            total_items=6,
            pass_rate=0.8333,
            avg_score=0.8333,
            total_cost_usd=0.090,
            avg_cost_usd=0.015,
            avg_latency_ms=400.0,
        ),
    ]

    frontier = compute_pareto_frontier(summaries)
    assert frontier == {"cheap", "routellm"}


@pytest.mark.asyncio
async def test_benchmark_runner_pareto_report_and_markdown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """BenchmarkRunner evaluates strategies, computes savings/Pareto, and hides text."""
    items = load_benchmark_items(_SAMPLE_PATH)
    strategies: list[BenchmarkStrategy] = [
        _AlwaysCheapStrategy(),
        _AlwaysExpensiveStrategy(),
        _RouteLLMStrategy(),
        _DominatedBloatedStrategy(),
    ]
    for strategy in strategies:
        assert isinstance(strategy, BenchmarkStrategy)

    runner = BenchmarkRunner()
    with caplog.at_level(logging.DEBUG, logger="routellm.evaluation.benchmark"):
        report = await runner.run(
            items,
            strategies,
            baseline_strategy="always_expensive",
        )

    assert report.dataset_size == 6
    assert report.baseline_strategy == "always_expensive"
    assert len(report.outcomes) == 24

    by_name = {summary.strategy_name: summary for summary in report.summaries}

    cheap = by_name["always_cheap"]
    assert cheap.pass_rate == pytest.approx(3 / 6)
    assert cheap.total_cost_usd == pytest.approx(0.006)
    assert cheap.cost_savings_pct == pytest.approx(90.0)
    assert cheap.is_pareto_optimal is True

    expensive = by_name["always_expensive"]
    assert expensive.pass_rate == pytest.approx(1.0)
    assert expensive.total_cost_usd == pytest.approx(0.060)
    assert expensive.cost_savings_pct == pytest.approx(0.0)
    assert expensive.is_pareto_optimal is False

    routed = by_name["routellm"]
    assert routed.pass_rate == pytest.approx(1.0)
    assert routed.total_cost_usd == pytest.approx(0.033)
    assert routed.cost_savings_pct == pytest.approx(45.0)
    assert routed.is_pareto_optimal is True

    bloated = by_name["bloated_legacy"]
    assert bloated.pass_rate == pytest.approx(5 / 6)
    assert bloated.total_cost_usd == pytest.approx(0.090)
    assert bloated.cost_savings_pct == pytest.approx(-50.0)
    assert bloated.is_pareto_optimal is False

    # Verify Markdown report formatting and round-trip JSON serialization.
    md = format_markdown_report(report)
    assert "| routellm | 100.0% | $0.0330 | 45.0% | 145.0 | Yes |" in md
    assert "| bloated_legacy | 83.3% | $0.0900 | -50.0% | 400.0 | No |" in md

    roundtrip = ParetoReport.model_validate_json(report.model_dump_json())
    assert roundtrip == report

    # Guardrail 4: prompt and response text must never be logged.
    for item in items:
        assert item.prompt not in caplog.text
    for response_text in _CORRECT_RESPONSES.values():
        assert response_text not in caplog.text
    assert "incorrect cheap answer" not in caplog.text
    assert "bench-math-1" in caplog.text
    assert "routellm" in caplog.text


class _OpenEndedStrategy:
    """Offline strategy returning a canned prose response for open-ended items."""

    @property
    def name(self) -> str:
        return "open_ended_pro"

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        _ = item
        return StrategyResponse(
            model_id="frontier-pro",
            response_text="Use a token bucket stored in Redis with per-tenant keys.",
            cost_usd=0.012,
            latency_ms=180.0,
        )


@pytest.mark.asyncio
async def test_benchmark_runner_uses_llm_judge_for_open_ended_items() -> None:
    """Open-ended items without ground-truth fields fall back to AsyncLLMJudge."""
    open_item = BenchmarkItem(
        item_id="bench-design-1",
        task_class="planning_design",
        bucket="architecture",
        prompt="Design a fault-tolerant rate limiter.",
    )
    runner = BenchmarkRunner(llm_judge=AsyncLLMJudge(_FakeJudgeClient()))

    report = await runner.run([open_item], [_OpenEndedStrategy()])

    assert report.dataset_size == 1
    assert len(report.outcomes) == 1
    assert report.outcomes[0].scorer == "llm_judge"
    assert report.outcomes[0].passed is True
    assert report.outcomes[0].score == pytest.approx(1.0)
    assert report.summaries[0].is_pareto_optimal is True
