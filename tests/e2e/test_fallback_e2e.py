"""End-to-end fallback tests (error lateral fallback, quality escalation, degraded response)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from routellm.contracts import (
    AnalysisResult,
    ErrorCode,
    GateResult,
    Message,
    ProviderResult,
    RouteRequest,
    Usage,
)
from routellm.gateway.app import create_app

ROOT = Path(__file__).resolve().parents[2]


class _FailFirstExecutor:
    def __init__(self) -> None:
        self.called_models: list[str] = []

    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        self.called_models.append(model_id)
        if len(self.called_models) == 1:
            return ProviderResult(
                model_id=model_id,
                error=ErrorCode.TIMEOUT,
                error_detail="simulated timeout",
                latency_ms=100,
                cost_usd=0.0,
            )
        return ProviderResult(
            model_id=model_id,
            text="recovered answer",
            usage=Usage(input_tokens=10, output_tokens=5),
            latency_ms=20,
            finish_reason="stop",
            cost_usd=0.00001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed"}


class _RejectFirstGate:
    def __init__(self, always_reject: bool = False) -> None:
        self._always_reject = always_reject
        self._calls = 0

    async def gate(
        self, req: RouteRequest, analysis: AnalysisResult, result: ProviderResult, q_hat: float
    ) -> GateResult:
        self._calls += 1
        if self._always_reject or self._calls == 1:
            return GateResult(accept=False, confidence=0.2, reasons=["TOO_SHORT"])
        return GateResult(accept=True, confidence=q_hat, reasons=[])


class _OkExecutor:
    def __init__(self) -> None:
        self.called_models: list[str] = []

    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        self.called_models.append(model_id)
        return ProviderResult(
            model_id=model_id,
            text=f"answer from {model_id}",
            usage=Usage(input_tokens=10, output_tokens=5),
            latency_ms=15,
            finish_reason="stop",
            cost_usd=0.00001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed"}


def test_error_fallback_recovers_on_hop_2() -> None:
    executor = _FailFirstExecutor()
    client = TestClient(create_app(config_dir=ROOT / "config", executor=executor))
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "What is Python?"}]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"]["content"] == "recovered answer"
    assert body["x_routellm"]["hops"] == 2
    assert len(executor.called_models) == 2
    assert executor.called_models[0] != executor.called_models[1]


def test_quality_gate_reject_escalates_to_hop_2() -> None:
    executor = _OkExecutor()
    client = TestClient(
        create_app(
            config_dir=ROOT / "config",
            executor=executor,
            evaluator=_RejectFirstGate(always_reject=False),
        )
    )
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Explain DNS"}]},
    )
    assert resp.status_code == 200
    assert resp.json()["x_routellm"]["hops"] == 2
    assert len(executor.called_models) == 2


def test_exhausted_hops_returns_degraded_best_effort() -> None:
    executor = _OkExecutor()
    client = TestClient(
        create_app(
            config_dir=ROOT / "config",
            executor=executor,
            evaluator=_RejectFirstGate(always_reject=True),
        )
    )
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Explain TLS"}]},
    )
    assert resp.status_code == 200
    meta = resp.json()["x_routellm"]
    assert meta["hops"] == 3
    assert "DEGRADED" in meta["flags"]
    assert "LOW_CONFIDENCE" in meta["flags"]
