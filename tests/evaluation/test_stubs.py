"""Unit tests for Day 1 deterministic evaluation stubs against contracts-v1."""

from __future__ import annotations

import inspect

import pytest

from routellm.contracts.models import (
    AnalysisResult,
    CapabilityStore,
    Evaluator,
    Features,
    GateResult,
    Message,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
)
from routellm.evaluation.stubs import StubCapabilityStore, StubEvaluator


def test_stubs_satisfy_runtime_protocols() -> None:
    """Both stub classes satisfy frozen contracts-v1 runtime protocols."""
    store: CapabilityStore = StubCapabilityStore()
    evaluator: Evaluator = StubEvaluator()

    assert isinstance(store, CapabilityStore)
    assert isinstance(evaluator, Evaluator)


def test_capability_store_protocol_signatures() -> None:
    """StubCapabilityStore methods match CapabilityStore async signatures."""
    for method_name in ("q_hat", "is_degraded", "update"):
        stub_method = getattr(StubCapabilityStore, method_name)
        proto_method = getattr(CapabilityStore, method_name)

        assert inspect.iscoroutinefunction(stub_method)
        assert inspect.iscoroutinefunction(proto_method)
        assert list(inspect.signature(stub_method).parameters) == list(
            inspect.signature(proto_method).parameters
        )

    update_params = inspect.signature(StubCapabilityStore.update).parameters
    assert update_params["weight"].default == 1.0


def test_evaluator_protocol_signature() -> None:
    """StubEvaluator.gate matches Evaluator.gate async signature."""
    assert inspect.iscoroutinefunction(StubEvaluator.gate)
    assert inspect.iscoroutinefunction(Evaluator.gate)
    assert list(inspect.signature(StubEvaluator.gate).parameters) == list(
        inspect.signature(Evaluator.gate).parameters
    )


@pytest.mark.asyncio
async def test_stub_capability_store_deterministic_outputs() -> None:
    """StubCapabilityStore returns fixed outputs and ignores update calls."""
    store = StubCapabilityStore()

    assert await store.q_hat("gpt-4o-mini", "factual_qa", "short") == (0.85, 10)
    assert await store.q_hat("claude-sonnet", "code_gen", "long") == (0.85, 10)
    assert await store.is_degraded("gpt-4o-mini", "factual_qa") is False
    assert await store.is_degraded("claude-sonnet", "code_gen") is False

    # update() must be a no-op with both default and explicit weight.
    await store.update("gpt-4o-mini", "factual_qa", "short", success=False)
    await store.update("gpt-4o-mini", "factual_qa", "short", success=False, weight=2.5)

    assert await store.q_hat("gpt-4o-mini", "factual_qa", "short") == (0.85, 10)
    assert await store.is_degraded("gpt-4o-mini", "factual_qa") is False


@pytest.mark.asyncio
async def test_stub_evaluator_deterministic_outputs() -> None:
    """StubEvaluator.gate always accepts with confidence=q_hat and empty reasons."""
    evaluator = StubEvaluator()
    req = RouteRequest(
        request_id="req-1",
        tenant_id="tenant-demo",
        messages=[Message(role="user", content="What is 2+2?")],
        max_output_tokens=512,
        deadline_ms=None,
    )
    analysis = AnalysisResult(
        features=Features(n_chars=12, est_input_tokens=3),
        difficulty=0.2,
        task_class=TaskClass.MATH,
        intent="arithmetic",
        privacy=PrivacyClass.PUBLIC,
        est_output_tokens=16,
        analyzer_version="test-v1",
    )
    result = ProviderResult(model_id="stub-model", text="4", latency_ms=12)

    gate_default = await evaluator.gate(req, analysis, result, q_hat=0.85)
    assert isinstance(gate_default, GateResult)
    assert gate_default.accept is True
    assert gate_default.confidence == pytest.approx(0.85)
    assert gate_default.reasons == []

    gate_low = await evaluator.gate(req, analysis, result, q_hat=0.42)
    assert gate_low.accept is True
    assert gate_low.confidence == pytest.approx(0.42)
    assert gate_low.reasons == []
