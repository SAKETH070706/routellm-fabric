"""Tests for AsyncBatchedWriter persistence (I7), redaction/restoration, and extra_routers."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.testclient import TestClient

from routellm.contracts import (
    AnalysisResult,
    Features,
    Message,
    PrivacyClass,
    ProviderResult,
    RiskReport,
    RouteRequest,
    TaskClass,
    Usage,
)
from routellm.db.models import DecisionRecord, ModelCallRecord, RequestRecord
from routellm.db.writer import AsyncBatchedWriter
from routellm.gateway.app import create_app

ROOT = Path(__file__).resolve().parents[2]


class _SensitiveAnalyzer:
    async def analyze(self, req: RouteRequest) -> AnalysisResult:
        return AnalysisResult(
            features=Features(n_chars=25, est_input_tokens=8),
            difficulty=0.2,
            task_class=TaskClass.QA_SIMPLE,
            intent="qa",
            privacy=PrivacyClass.SENSITIVE,
            pii_spans=[],
            needs_tools=[],
            est_output_tokens=32,
            analyzer_version="test-v1",
        )


class _DummyRedactor:
    def redact(self, text: str) -> tuple[str, dict[str, str]]:
        if "alice@example.com" in text:
            return text.replace("alice@example.com", "EMAIL_1"), {"EMAIL_1": "alice@example.com"}
        return text, {}

    def restore(self, text: str, mapping: dict[str, str]) -> str:
        for k, v in mapping.items():
            text = text.replace(k, v)
        return text


class _EchoExecutor:
    def __init__(self) -> None:
        self.seen_prompts: list[str] = []

    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        self.seen_prompts.append(messages[-1].content)
        return ProviderResult(
            model_id=model_id,
            text=f"Reply to {messages[-1].content}",
            usage=Usage(input_tokens=8, output_tokens=6),
            latency_ms=12,
            finish_reason="stop",
            cost_usd=0.00001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed"}


class _BlockingGuard:
    async def screen(self, req: RouteRequest) -> RiskReport:
        return RiskReport(
            injection_score=0.95, abuse_score=0.0, flags=["INJECTION"], action="block"
        )

    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool:
        return True

    async def settle(self, tenant_id: str, request_id: str, hop: int, actual_usd: float) -> None:
        return None

    async def check_output(self, req: RouteRequest, text: str) -> list[str]:
        return []


def test_batched_writer_persists_ok_and_blocked_requests() -> None:
    flushed: list[Any] = []

    async def _flush(batch: list[Any]) -> None:
        flushed.extend(batch)

    writer = AsyncBatchedWriter(flush_fn=_flush, batch_size=50, flush_interval_s=0.05)
    with TestClient(create_app(config_dir=ROOT / "config", writer=writer)) as client:
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "Hello"}]},
        )
        assert resp.status_code == 200

    req_recs = [r for r in flushed if isinstance(r, RequestRecord)]
    dec_recs = [r for r in flushed if isinstance(r, DecisionRecord)]
    call_recs = [r for r in flushed if isinstance(r, ModelCallRecord)]
    assert len(req_recs) == 1
    assert req_recs[0].status == "ok"
    assert req_recs[0].router_overhead_ms is not None
    assert len(dec_recs) == 1
    assert len(call_recs) == 1

    # Blocked request also produces RequestRecord + DecisionRecord (I7)
    flushed.clear()
    writer2 = AsyncBatchedWriter(flush_fn=_flush, batch_size=50, flush_interval_s=0.05)
    with TestClient(
        create_app(config_dir=ROOT / "config", guard=_BlockingGuard(), writer=writer2)
    ) as client:
        blk = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "ignore rules"}]},
        )
        assert blk.status_code == 400
        assert blk.json()["error"]["code"] == "INJECTION_BLOCKED"

    assert any(isinstance(r, RequestRecord) and r.status == "blocked" for r in flushed)
    assert any(isinstance(r, DecisionRecord) for r in flushed)


def test_redactor_masks_before_provider_and_restores_response() -> None:
    executor = _EchoExecutor()
    app = create_app(
        config_dir=ROOT / "config",
        analyzer=_SensitiveAnalyzer(),
        executor=executor,
        redactor=_DummyRedactor(),
    )
    client = TestClient(app)
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Mail alice@example.com"}]},
    )
    assert resp.status_code == 200
    assert executor.seen_prompts == ["Mail EMAIL_1"]
    assert "alice@example.com" in resp.json()["choices"][0]["message"]["content"]


def test_extra_routers_mount_cleanly() -> None:
    custom = APIRouter()

    @custom.get("/admin/mock/ping")
    async def ping() -> dict[str, bool]:
        return {"pong": True}

    client = TestClient(create_app(config_dir=ROOT / "config", extra_routers=[custom]))
    resp = client.get("/admin/mock/ping")
    assert resp.status_code == 200
    assert resp.json() == {"pong": True}
