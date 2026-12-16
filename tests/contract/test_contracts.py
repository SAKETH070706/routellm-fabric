"""Shared contract test suite verifying all Protocol implementations and configs."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from routellm.contracts import (
    AnalysisResult,
    Analyzer,
    CapabilityStore,
    Evaluator,
    Executor,
    GateResult,
    Guard,
    Message,
    ModelSpec,
    ProviderResult,
    RiskReport,
    RouteDecision,
    Router,
    RouteRequest,
    TenantState,
    Tool,
    ToolResult,
)
from routellm.stubs import (
    StubAnalyzer,
    StubCapabilityStore,
    StubEvaluator,
    StubExecutor,
    StubGuard,
    StubRouter,
    StubTool,
)

ROOT = Path(__file__).resolve().parents[2]


def _sample_request() -> RouteRequest:
    return RouteRequest(
        request_id="req_contract_01",
        tenant_id="tenant_demo",
        messages=[Message(role="user", content="What is Python?")],
    )


def _sample_tenant() -> TenantState:
    return TenantState(
        tenant_id="tenant_demo",
        remaining_usd=5.0,
        per_request_cap_usd=0.05,
    )


def test_stubs_implement_protocols() -> None:
    assert isinstance(StubGuard(), Guard)
    assert isinstance(StubAnalyzer(), Analyzer)
    assert isinstance(StubTool(), Tool)
    assert isinstance(StubCapabilityStore(), CapabilityStore)
    assert isinstance(StubRouter(), Router)
    assert isinstance(StubExecutor(), Executor)
    assert isinstance(StubEvaluator(), Evaluator)


@pytest.mark.asyncio
async def test_guard_reserve_and_settle_per_hop() -> None:
    guard = StubGuard()
    assert isinstance(await guard.screen(_sample_request()), RiskReport)
    assert await guard.reserve("tenant_demo", "req_1", 1, 0.01) is True
    # Idempotent per (tenant, request, hop)
    assert await guard.reserve("tenant_demo", "req_1", 1, 0.01) is True
    assert await guard.reserve("tenant_demo", "req_1", 2, 0.02) is True
    await guard.settle("tenant_demo", "req_1", 1, 0.005)
    assert await guard.check_output(_sample_request(), "safe output") == []


@pytest.mark.asyncio
async def test_analyzer_and_tool_contracts() -> None:
    req = _sample_request()
    analysis = await StubAnalyzer().analyze(req)
    assert isinstance(analysis, AnalysisResult)
    assert 0.0 <= analysis.difficulty <= 1.0

    tool = StubTool()
    res = await tool.run(req, analysis)
    assert isinstance(res, ToolResult)
    assert res.untrusted is True


@pytest.mark.asyncio
async def test_router_and_fallback_contract() -> None:
    req = _sample_request()
    analysis = await StubAnalyzer().analyze(req)
    router = StubRouter()
    decision = await router.decide(req, analysis, _sample_tenant())
    assert isinstance(decision, RouteDecision)
    assert decision.chosen_model_id is not None

    failed = [ProviderResult(model_id=c.model_id) for c in decision.ranked]
    nxt = await router.next_candidate(decision, failed, "error", 5000, 1.0)
    assert nxt is None


@pytest.mark.asyncio
async def test_executor_never_raises_and_evaluator_gate() -> None:
    req = _sample_request()
    analysis = await StubAnalyzer().analyze(req)
    executor = StubExecutor()
    res = await executor.call("mock-s", req.messages, req.max_output_tokens, 5.0)
    assert isinstance(res, ProviderResult)
    health = await executor.get_health("mock-s")
    assert isinstance(health, dict)

    gate = await StubEvaluator().gate(req, analysis, res, 0.9)
    assert isinstance(gate, GateResult)
    assert gate.accept is True


@pytest.mark.asyncio
async def test_capability_store_contract() -> None:
    store = StubCapabilityStore()
    q, n = await store.q_hat("mock-s", "qa_simple", "low")
    assert 0.0 <= q <= 1.0
    assert n >= 0
    assert await store.is_degraded("mock-s", "qa_simple") is False
    await store.update("mock-s", "qa_simple", "low", success=True, weight=1.0)


def test_config_yaml_files_validate() -> None:
    models_raw = yaml.safe_load((ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    assert models_raw["version"] == 1
    specs = [ModelSpec(**m) for m in models_raw["models"]]
    assert len(specs) >= 5

    policies_raw = yaml.safe_load((ROOT / "config" / "policies.yaml").read_text(encoding="utf-8"))
    assert policies_raw["version"] == 3
    assert "balanced" in policies_raw["profiles"]

    tools_raw = yaml.safe_load((ROOT / "config" / "tools.yaml").read_text(encoding="utf-8"))
    assert tools_raw["version"] == 1
