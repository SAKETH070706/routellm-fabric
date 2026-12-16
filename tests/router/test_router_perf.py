"""Performance check for PolicyRouter decision latency (NFR-3: p95 <= 5 ms)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from routellm.contracts import (
    AnalysisResult,
    Features,
    Message,
    PrivacyClass,
    RouteRequest,
    TaskClass,
    TenantState,
)
from routellm.gateway.config import ConfigStore
from routellm.router import PolicyRouter
from routellm.stubs import StubCapabilityStore, StubExecutor

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.asyncio
async def test_router_decision_p95_under_5ms() -> None:
    router = PolicyRouter(
        config_store=ConfigStore(ROOT / "config"),
        capability_store=StubCapabilityStore(),
        executor=StubExecutor(),
    )
    req = RouteRequest(
        request_id="req_perf",
        tenant_id="t1",
        messages=[Message(role="user", content="What is Python?")],
    )
    analysis = AnalysisResult(
        features=Features(n_chars=15, est_input_tokens=4),
        difficulty=0.2,
        task_class=TaskClass.QA_SIMPLE,
        intent="qa",
        privacy=PrivacyClass.PUBLIC,
        pii_spans=[],
        needs_tools=[],
        est_output_tokens=64,
        analyzer_version="perf-v1",
    )
    tenant = TenantState(tenant_id="t1", remaining_usd=5.0, per_request_cap_usd=0.05)

    # Warm up once
    await router.decide(req, analysis, tenant)

    latencies_ms: list[float] = []
    for _ in range(50):
        t0 = time.perf_counter()
        await router.decide(req, analysis, tenant)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    latencies_ms.sort()
    p95 = latencies_ms[int(0.95 * len(latencies_ms)) - 1]
    assert p95 <= 5.0, f"Router decision p95 too high: {p95:.3f} ms"
