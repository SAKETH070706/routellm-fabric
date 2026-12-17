"""ARQ background evaluation worker for RouteLLM Module M4."""

from __future__ import annotations

import logging
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from routellm.contracts.models import CapabilityStore
from routellm.evaluation.drift_detector import DriftState
from routellm.evaluation.llm_judge import JudgeVerdict
from routellm.evaluation.objective_scorers import (
    ObjectiveScoreResult,
    score_code,
    score_json,
    score_math,
    score_mcq,
)

logger = logging.getLogger(__name__)


@runtime_checkable
class ResponseJudge(Protocol):
    """Protocol for async LLM judges invoked by the background worker."""

    async def evaluate(
        self,
        prompt: str,
        response_text: str,
        *,
        request_id: str = "",
        model_id: str = "",
        task_class: str = "",
        bucket: str = "",
    ) -> JudgeVerdict:
        """Return a validated JudgeVerdict for a prompt/response pair."""
        ...


@runtime_checkable
class DriftDetector(Protocol):
    """Protocol for drift detectors notified by the background worker."""

    async def observe(
        self,
        model_id: str,
        task_class: str,
        success: bool,
        baseline: float | None = None,
    ) -> DriftState:
        """Record an observation and return the updated drift state."""
        ...


class EvalJobPayload(BaseModel):
    """Input payload for a background evaluation ARQ job."""

    request_id: str
    model_id: str
    task_class: str
    bucket: str
    prompt: str
    response_text: str
    expected_answer: str | None = None
    expected_choice: str | None = None
    required_keys: list[str] | None = None
    test_code: str | None = None
    weight: float = 1.0


def _try_objective_score(payload: EvalJobPayload) -> ObjectiveScoreResult | None:
    """Run the matching offline objective scorer if ground-truth fields exist."""
    if payload.expected_answer is not None:
        return score_math(payload.response_text, payload.expected_answer)
    if payload.expected_choice is not None:
        return score_mcq(payload.response_text, payload.expected_choice)
    if payload.required_keys is not None:
        return score_json(payload.response_text, required_keys=payload.required_keys)
    if payload.test_code is not None:
        return score_code(payload.response_text, payload.test_code)
    return None


async def evaluate_response_job(
    ctx: dict[str, Any],
    payload_data: dict[str, Any],
) -> dict[str, Any]:
    """ARQ background job: score response, update CapabilityStore, return summary."""
    payload = EvalJobPayload.model_validate(payload_data)

    raw_store = ctx.get("capability_store")
    if not isinstance(raw_store, CapabilityStore):
        raise TypeError("ctx['capability_store'] must implement CapabilityStore")

    objective = _try_objective_score(payload)
    if objective is not None:
        scorer_type = objective.scorer
        passed = objective.passed
        score = objective.score
    else:
        raw_judge = ctx.get("llm_judge")
        if not isinstance(raw_judge, ResponseJudge):
            raise TypeError("ctx['llm_judge'] is required when no objective ground truth is given")
        verdict = await raw_judge.evaluate(
            payload.prompt,
            payload.response_text,
            request_id=payload.request_id,
            model_id=payload.model_id,
            task_class=payload.task_class,
            bucket=payload.bucket,
        )
        scorer_type = "llm_judge"
        passed = verdict.passed
        # Normalize 1..5 judge score into [0.0, 1.0].
        score = verdict.score / 5.0

    raw_detector = ctx.get("drift_detector")
    current_q_hat: float | None = None
    if isinstance(raw_detector, DriftDetector):
        current_q_hat, _ = await raw_store.q_hat(
            payload.model_id,
            payload.task_class,
            payload.bucket,
        )

    await raw_store.update(
        payload.model_id,
        payload.task_class,
        payload.bucket,
        success=passed,
        weight=payload.weight,
    )

    if isinstance(raw_detector, DriftDetector):
        await raw_detector.observe(
            payload.model_id,
            payload.task_class,
            success=passed,
            baseline=current_q_hat,
        )

    logger.info(
        "eval_worker_completed request_id=%s model_id=%s task_class=%s "
        "bucket=%s score=%.4f passed=%s scorer_type=%s",
        payload.request_id,
        payload.model_id,
        payload.task_class,
        payload.bucket,
        score,
        passed,
        scorer_type,
    )

    return {
        "request_id": payload.request_id,
        "scorer": scorer_type,
        "passed": passed,
        "score": score,
    }
