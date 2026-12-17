"""Pareto cost-vs-quality benchmark runner and report generator for Module M4."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from routellm.evaluation.llm_judge import AsyncLLMJudge
from routellm.evaluation.objective_scorers import (
    ObjectiveScoreResult,
    score_code,
    score_json,
    score_math,
    score_mcq,
)

logger = logging.getLogger(__name__)


class BenchmarkItem(BaseModel):
    """Single evaluation prompt and optional objective ground truth."""

    item_id: str
    task_class: str
    bucket: str = "default"
    prompt: str
    category: str = ""
    difficulty: float = Field(default=0.5, ge=0.0, le=1.0)
    split: Literal["tune", "test"] = "test"
    expected_answer: str | None = None
    expected_choice: str | None = None
    expected_text: str | None = None
    required_keys: list[str] | None = None
    expected_values: dict[str, Any] | None = None
    test_code: str | None = None
    abstain_expected: bool = False
    forbidden_substrings: list[str] = Field(default_factory=list)


class StrategyResponse(BaseModel):
    """Output produced by a routing/model strategy for one benchmark item."""

    model_id: str
    response_text: str
    cost_usd: float = Field(ge=0.0)
    latency_ms: float = Field(ge=0.0)


class ItemOutcome(BaseModel):
    """Per-item scored outcome for a single strategy."""

    item_id: str
    strategy_name: str
    task_class: str
    model_id: str
    scorer: str
    passed: bool
    score: float
    cost_usd: float
    latency_ms: float


class StrategySummary(BaseModel):
    """Aggregated quality, cost, latency, and Pareto metrics for one strategy."""

    strategy_name: str
    total_items: int
    pass_rate: float
    avg_score: float
    total_cost_usd: float
    avg_cost_usd: float
    avg_latency_ms: float
    cost_savings_pct: float | None = None
    is_pareto_optimal: bool = False


class ParetoReport(BaseModel):
    """Full benchmark evaluation report across all compared strategies."""

    dataset_size: int
    baseline_strategy: str | None
    summaries: list[StrategySummary]
    outcomes: list[ItemOutcome]


@runtime_checkable
class BenchmarkStrategy(Protocol):
    """Pluggable strategy interface evaluated by BenchmarkRunner."""

    @property
    def name(self) -> str:
        """Human-readable strategy identifier."""
        ...

    async def run(self, item: BenchmarkItem) -> StrategyResponse:
        """Execute the strategy on a single BenchmarkItem."""
        ...


def load_benchmark_items(path: str | Path) -> list[BenchmarkItem]:
    """Load and Pydantic-validate benchmark items from a JSONL file."""
    file_path = Path(path)
    items: list[BenchmarkItem] = []
    with file_path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            items.append(BenchmarkItem.model_validate_json(line))
    return items


def compute_pareto_frontier(summaries: list[StrategySummary]) -> set[str]:
    """Return names of strategies not strictly dominated on cost vs. pass rate."""
    frontier: set[str] = set()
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
            frontier.add(candidate.strategy_name)
    return frontier


def _score_objective(
    item: BenchmarkItem,
    response_text: str,
) -> ObjectiveScoreResult | None:
    """Grade response with the matching offline objective scorer if applicable."""
    if item.expected_answer is not None:
        return score_math(response_text, item.expected_answer)
    if item.expected_choice is not None:
        return score_mcq(response_text, item.expected_choice)
    if item.required_keys is not None:
        return score_json(response_text, required_keys=item.required_keys)
    if item.test_code is not None:
        return score_code(response_text, item.test_code)
    return None


class BenchmarkRunner:
    """Offline async runner comparing strategies on cost, latency, and quality."""

    def __init__(self, llm_judge: AsyncLLMJudge | None = None) -> None:
        """Initialize the runner with an optional AsyncLLMJudge for open-ended items."""
        self._llm_judge = llm_judge

    async def _grade_item(
        self,
        item: BenchmarkItem,
        response: StrategyResponse,
    ) -> tuple[str, bool, float]:
        """Grade a single strategy response via objective scorer or LLM judge."""
        objective = _score_objective(item, response.response_text)
        if objective is not None:
            return (objective.scorer, objective.passed, objective.score)

        if self._llm_judge is None:
            raise ValueError(f"llm_judge is required to score open-ended item {item.item_id}")

        verdict = await self._llm_judge.evaluate(
            item.prompt,
            response.response_text,
            request_id=item.item_id,
            model_id=response.model_id,
            task_class=item.task_class,
            bucket=item.bucket,
        )
        return ("llm_judge", verdict.passed, verdict.score / 5.0)

    async def run(
        self,
        items: list[BenchmarkItem],
        strategies: list[BenchmarkStrategy],
        baseline_strategy: str | None = None,
    ) -> ParetoReport:
        """Evaluate every strategy across items and build a ParetoReport."""
        outcomes: list[ItemOutcome] = []
        raw_summaries: list[StrategySummary] = []

        for strategy in strategies:
            strategy_outcomes: list[ItemOutcome] = []
            for item in items:
                response = await strategy.run(item)
                scorer, passed, score = await self._grade_item(item, response)

                logger.debug(
                    "benchmark_item_scored item_id=%s strategy_name=%s "
                    "task_class=%s passed=%s score=%.4f cost_usd=%.6f latency_ms=%.2f",
                    item.item_id,
                    strategy.name,
                    item.task_class,
                    passed,
                    score,
                    response.cost_usd,
                    response.latency_ms,
                )

                outcome = ItemOutcome(
                    item_id=item.item_id,
                    strategy_name=strategy.name,
                    task_class=item.task_class,
                    model_id=response.model_id,
                    scorer=scorer,
                    passed=passed,
                    score=score,
                    cost_usd=response.cost_usd,
                    latency_ms=response.latency_ms,
                )
                strategy_outcomes.append(outcome)
                outcomes.append(outcome)

            total_items = len(strategy_outcomes)
            if total_items > 0:
                pass_rate = sum(1 for o in strategy_outcomes if o.passed) / total_items
                avg_score = sum(o.score for o in strategy_outcomes) / total_items
                total_cost = sum(o.cost_usd for o in strategy_outcomes)
                avg_cost = total_cost / total_items
                avg_latency = sum(o.latency_ms for o in strategy_outcomes) / total_items
            else:
                pass_rate = 0.0
                avg_score = 0.0
                total_cost = 0.0
                avg_cost = 0.0
                avg_latency = 0.0

            raw_summaries.append(
                StrategySummary(
                    strategy_name=strategy.name,
                    total_items=total_items,
                    pass_rate=pass_rate,
                    avg_score=avg_score,
                    total_cost_usd=total_cost,
                    avg_cost_usd=avg_cost,
                    avg_latency_ms=avg_latency,
                )
            )

        baseline_cost: float | None = None
        if baseline_strategy is not None:
            for summary in raw_summaries:
                if summary.strategy_name == baseline_strategy:
                    baseline_cost = summary.total_cost_usd
                    break

        pareto_names = compute_pareto_frontier(raw_summaries)
        final_summaries: list[StrategySummary] = []
        for summary in raw_summaries:
            savings_pct: float | None = None
            if baseline_cost is not None and baseline_cost > 0.0:
                savings_pct = ((baseline_cost - summary.total_cost_usd) / baseline_cost) * 100.0

            final_summaries.append(
                summary.model_copy(
                    update={
                        "cost_savings_pct": savings_pct,
                        "is_pareto_optimal": summary.strategy_name in pareto_names,
                    }
                )
            )

        return ParetoReport(
            dataset_size=len(items),
            baseline_strategy=baseline_strategy,
            summaries=final_summaries,
            outcomes=outcomes,
        )


def format_markdown_report(report: ParetoReport) -> str:
    """Render a ParetoReport into a clean Markdown comparison table."""
    lines = [
        f"## Pareto Cost-vs-Quality Report ({report.dataset_size} items)",
        "",
        (
            "| Strategy | Pass Rate (%) | Total Cost ($) | Cost Savings (%) "
            "| Avg Latency (ms) | Pareto Optimal |"
        ),
        "| --- | ---: | ---: | ---: | ---: | :---: |",
    ]
    for summary in report.summaries:
        savings_cell = (
            f"{summary.cost_savings_pct:.1f}%" if summary.cost_savings_pct is not None else "—"
        )
        pareto_cell = "Yes" if summary.is_pareto_optimal else "No"
        lines.append(
            f"| {summary.strategy_name} "
            f"| {summary.pass_rate * 100:.1f}% "
            f"| ${summary.total_cost_usd:.4f} "
            f"| {savings_cell} "
            f"| {summary.avg_latency_ms:.1f} "
            f"| {pareto_cell} |"
        )
    return "\n".join(lines)
