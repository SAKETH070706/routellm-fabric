"""Mock drift simulation script demonstrating live detection delay and routing shift."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from routellm.contracts.models import (
    AnalysisResult,
    Features,
    Message,
    PolicyProfile,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
    TenantState,
)
from routellm.evaluation.capability_store import (
    BetaCapabilityStore,
    InMemoryBackend,
    InMemoryCache,
)
from routellm.evaluation.drift_detector import EWMADriftDetector
from routellm.gateway.config import ConfigStore
from routellm.providers.mock import MockControlRequest, MockProvider
from routellm.router.engine import PolicyRouter
from routellm.worker.eval_worker import evaluate_response_job


class DriftSimulationResult(BaseModel):
    """Measured drift detection delay and routing traffic shift."""

    target_model_id: str
    warmup_requests: int
    degraded_requests: int
    detection_delay: int | None
    pre_drift_target_share: float
    post_drift_target_share: float
    degraded_flag_final: bool


async def run_drift_simulation(
    *,
    target_model_id: str = "ext-small",
    warmup_requests: int = 20,
    degraded_requests: int = 55,
    config_dir: Path = Path("config"),
    seed: int = 42,
) -> DriftSimulationResult:
    """Degrade a mock model mid-run and measure detection delay and routing shift."""
    cfg_store = ConfigStore(config_dir)
    mock_provider = MockProvider(seed=seed)

    # Seed ext-small healthy (0.92) and ext-medium reliably healthy (0.92).
    mock_provider.update_config(
        MockControlRequest(
            model_id=target_model_id,
            quality=0.92,
            latency_ms=1,
            failure_rate=None,
        )
    )
    mock_provider.update_config(
        MockControlRequest(
            model_id="ext-medium",
            quality=0.92,
            latency_ms=1,
            failure_rate=None,
        )
    )
    mock_provider.update_config(
        MockControlRequest(
            model_id="ext-large",
            quality=0.96,
            latency_ms=1,
            failure_rate=None,
        )
    )

    # Seed prior overrides so router prefers ext-small during healthy phase.
    prior_overrides = {
        (target_model_id, TaskClass.MATH.value, "low"): (9.0, 1.0),
        ("ext-medium", TaskClass.MATH.value, "low"): (8.5, 1.5),
        ("ext-large", TaskClass.MATH.value, "low"): (9.0, 1.0),
    }
    cap_store = BetaCapabilityStore(
        backend=InMemoryBackend(),
        cache=InMemoryCache(),
        prior_overrides=prior_overrides,
        decay=0.995,
    )
    drift_detector = EWMADriftDetector(
        capability_store=cap_store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=10,
        default_baseline=0.88,
    )

    class _SimExecutor:
        async def call(
            self,
            model_id: str,
            messages: list[Message],
            max_output_tokens: int,
            timeout_s: float,
        ) -> ProviderResult:
            spec = next(m for m in cfg_store.current.models.models if m.id == model_id)
            return await mock_provider.call(spec, messages, max_output_tokens, timeout_s)

        async def get_health(self, model_id: str) -> dict[str, Any]:
            return {
                "status": "healthy",
                "latency_p50_ms": 50 if model_id == target_model_id else 200,
            }

    executor = _SimExecutor()
    router = PolicyRouter(cfg_store, cap_store, executor)
    tenant = TenantState(
        tenant_id="drift-sim",
        remaining_usd=100.0,
        per_request_cap_usd=1.0,
    )
    ctx = {"capability_store": cap_store, "drift_detector": drift_detector}

    pre_choices: list[str] = []
    for idx in range(warmup_requests):
        req = RouteRequest(
            request_id=f"sim-pre-{idx}",
            tenant_id="drift-sim",
            messages=[Message(role="user", content="Compute 6 * 7.")],
            profile=PolicyProfile.BALANCED,
            max_output_tokens=256,
            deadline_ms=5000,
        )
        analysis = AnalysisResult(
            features=Features(n_chars=14, est_input_tokens=4),
            difficulty=0.20,
            task_class=TaskClass.MATH,
            intent="math",
            privacy=PrivacyClass.PUBLIC,
            est_output_tokens=32,
            analyzer_version="sim-v1",
        )
        decision = await router.decide(req, analysis, tenant)
        chosen = decision.chosen_model_id or target_model_id
        pre_choices.append(chosen)

        prov_res = await executor.call(chosen, req.messages, 256, 5.0)
        resp_text = "#### 42" if getattr(prov_res, "text", "") else "#### 0"
        await evaluate_response_job(
            ctx,
            {
                "request_id": req.request_id,
                "model_id": chosen,
                "task_class": TaskClass.MATH.value,
                "bucket": "low",
                "prompt": "Compute 6 * 7.",
                "response_text": resp_text,
                "expected_answer": "42",
            },
        )

    # Inject sudden degradation on target_model_id (0.92 -> 0.25).
    mock_provider.update_config(
        MockControlRequest(
            model_id=target_model_id,
            quality=0.25,
            latency_ms=1,
            failure_rate=None,
        )
    )

    detection_delay: int | None = None
    post_choices: list[str] = []
    post_drift_choices: list[str] = []

    for idx in range(degraded_requests):
        req = RouteRequest(
            request_id=f"sim-deg-{idx}",
            tenant_id="drift-sim",
            messages=[Message(role="user", content="Compute 6 * 7.")],
            profile=PolicyProfile.BALANCED,
            max_output_tokens=256,
            deadline_ms=5000,
        )
        analysis = AnalysisResult(
            features=Features(n_chars=14, est_input_tokens=4),
            difficulty=0.20,
            task_class=TaskClass.MATH,
            intent="math",
            privacy=PrivacyClass.PUBLIC,
            est_output_tokens=32,
            analyzer_version="sim-v1",
        )
        decision = await router.decide(req, analysis, tenant)
        chosen = decision.chosen_model_id or target_model_id
        post_choices.append(chosen)
        if detection_delay is not None:
            post_drift_choices.append(chosen)

        prov_res = await executor.call(chosen, req.messages, 256, 5.0)
        resp_text = "#### 42" if getattr(prov_res, "text", "") else "#### 0"
        await evaluate_response_job(
            ctx,
            {
                "request_id": req.request_id,
                "model_id": chosen,
                "task_class": TaskClass.MATH.value,
                "bucket": "low",
                "prompt": "Compute 6 * 7.",
                "response_text": resp_text,
                "expected_answer": "42",
            },
        )

        if detection_delay is None and await cap_store.is_degraded(
            target_model_id, TaskClass.MATH.value
        ):
            detection_delay = idx + 1

    pre_share = (
        sum(1 for m in pre_choices if m == target_model_id) / len(pre_choices)
        if pre_choices
        else 0.0
    )
    tail = post_drift_choices if post_drift_choices else post_choices
    post_share = sum(1 for m in tail if m == target_model_id) / len(tail) if tail else 0.0

    return DriftSimulationResult(
        target_model_id=target_model_id,
        warmup_requests=warmup_requests,
        degraded_requests=degraded_requests,
        detection_delay=detection_delay,
        pre_drift_target_share=round(pre_share, 4),
        post_drift_target_share=round(post_share, 4),
        degraded_flag_final=await cap_store.is_degraded(target_model_id, TaskClass.MATH.value),
    )


if __name__ == "__main__":
    result = asyncio.run(run_drift_simulation())
    print(
        f"Drift Simulation ({result.target_model_id}): "
        f"detection_delay={result.detection_delay} requests, "
        f"pre_drift_share={result.pre_drift_target_share:.1%}, "
        f"post_drift_share={result.post_drift_target_share:.1%}, "
        f"degraded={result.degraded_flag_final}"
    )
