"""Regression tests for M1 hardening: calculator/degraded audit, RBAC, telemetry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.testclient import TestClient

from routellm.contracts import (
    AnalysisResult,
    Features,
    GateResult,
    Message,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
    Usage,
)
from routellm.db.models import RequestRecord
from routellm.db.writer import AsyncBatchedWriter
from routellm.gateway.admin import AdminTelemetryStore, build_admin_router
from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.security import KeyRing, TextCipher
from routellm.stubs import StubCapabilityStore, StubExecutor, StubTool

ROOT = Path(__file__).resolve().parents[2]


class _MathAnalyzer:
    async def analyze(self, req: RouteRequest) -> AnalysisResult:
        return AnalysisResult(
            features=Features(n_chars=10, est_input_tokens=4, has_math=True),
            difficulty=0.1,
            task_class=TaskClass.MATH,
            intent="arithmetic",
            privacy=PrivacyClass.PUBLIC,
            pii_spans=[],
            needs_tools=["calculator"],
            est_output_tokens=16,
            analyzer_version="test-v1",
        )


class _RecordingAuditLedger:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def append(
        self,
        *,
        actor: str,
        event: str,
        payload: Any = None,
        tenant_id: str | None = None,
    ) -> None:
        self.events.append((event, dict(payload or {})))


class _AlwaysRejectGate:
    async def gate(
        self, req: RouteRequest, analysis: AnalysisResult, result: ProviderResult, q_hat: float
    ) -> GateResult:
        return GateResult(accept=False, confidence=0.2, reasons=["TOO_SHORT"])


class _LeakingOutputGuard:
    async def screen(self, req: RouteRequest) -> Any:
        from routellm.contracts import RiskReport

        return RiskReport(action="allow")

    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool:
        return True

    async def settle(self, tenant_id: str, request_id: str, hop: int, actual_usd: float) -> None:
        return None

    async def check_output(self, req: RouteRequest, text: str) -> list[str]:
        return ["CANARY_LEAK"]


class _OkExec:
    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        return ProviderResult(
            model_id=model_id,
            text="some degraded text",
            usage=Usage(input_tokens=8, output_tokens=4),
            latency_ms=10,
            finish_reason="stop",
            cost_usd=0.00001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed"}


def test_calculator_skip_llm_encrypts_and_audits_and_records_telemetry() -> None:
    flushed: list[Any] = []

    async def _flush(batch: list[Any]) -> None:
        flushed.extend(batch)

    async def _retain_true(_tenant_id: str) -> bool:
        return True

    cipher = TextCipher(KeyRing(keys={"k1": b"\x02" * 32}, active_key_id="k1"))
    ledger = _RecordingAuditLedger()
    telemetry = AdminTelemetryStore()
    writer = AsyncBatchedWriter(flush_fn=_flush, batch_size=50, flush_interval_s=0.05)

    with TestClient(
        create_app(
            config_dir=ROOT / "config",
            analyzer=_MathAnalyzer(),
            tools={"calculator": StubTool("calculator")},
            writer=writer,
            encryptor=cipher,
            retain_text_resolver=_retain_true,
            audit_ledger=ledger,
            telemetry_hook=telemetry.record,
        )
    ) as client:
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": "6 * 7"}]},
        )
        assert resp.status_code == 200

    req_recs = [r for r in flushed if isinstance(r, RequestRecord)]
    assert len(req_recs) == 1
    assert req_recs[0].prompt_enc is not None
    assert req_recs[0].response_enc is not None
    assert any(
        ev == "request.completed" and p.get("model_id") == "tool:calculator"
        for ev, p in ledger.events
    )
    assert len(telemetry.requests) == 1


def test_degraded_path_runs_guard_out_and_blocks_canary_leak() -> None:
    ledger = _RecordingAuditLedger()
    client = TestClient(
        create_app(
            config_dir=ROOT / "config",
            guard=_LeakingOutputGuard(),
            executor=_OkExec(),
            evaluator=_AlwaysRejectGate(),
            audit_ledger=ledger,
        )
    )
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "INJECTION_BLOCKED"
    assert any(ev == "request.blocked" for ev, _ in ledger.events)


def test_admin_router_enforces_rbac_dependencies() -> None:
    async def _require_admin(request: Request) -> None:
        if request.headers.get("X-Role") != "admin":
            raise HTTPException(status_code=403, detail="Admin required")

    cfg_store = ConfigStore(ROOT / "config")
    admin_router = build_admin_router(
        config_store=cfg_store,
        executor=StubExecutor(),
        capability_store=StubCapabilityStore(),
        read_dependencies=[Depends(_require_admin)],
        write_dependencies=[Depends(_require_admin)],
    )
    client = TestClient(
        create_app(
            config_dir=ROOT / "config",
            config_store=cfg_store,
            admin_write_dependencies=[Depends(_require_admin)],
            extra_routers=[admin_router],
        )
    )
    assert client.get("/admin/stats/summary").status_code == 403
    assert client.post("/admin/config/reload").status_code == 403
    assert client.get("/admin/stats/summary", headers={"X-Role": "admin"}).status_code == 200
    assert client.post("/admin/config/reload", headers={"X-Role": "admin"}).status_code == 200
