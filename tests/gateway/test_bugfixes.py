"""Regression tests for M1 & M2 audit bugfixes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from routellm.contracts import (
    AnalysisResult,
    ErrorCode,
    Features,
    Message,
    PrivacyClass,
    RouteRequest,
    TaskClass,
)
from routellm.db.writer import AsyncBatchedWriter
from routellm.gateway.app import create_app
from routellm.gateway.config import BreakerConfig, ConfigStore
from routellm.gateway.main import app as main_app
from routellm.providers import CircuitBreaker, OpenAICompatibleExecutor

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


@respx.mock
def test_main_app_wires_executor_and_mock_control_and_metrics() -> None:
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            },
        )
    )
    respx.post("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 4, "completion_tokens": 2},
            },
        )
    )

    client = TestClient(main_app)
    ctrl = client.post("/admin/mock/control", json={"model_id": "mock-s", "latency_ms": 5})
    assert ctrl.status_code == 200
    assert ctrl.json()["ok"] is True

    chat = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert chat.status_code == 200

    metrics_text = client.get("/metrics").text
    assert "routellm_gateway_latency_ms" in metrics_text
    assert "routellm_providers_breaker_open" in metrics_text


def test_sensitive_without_redactor_forces_local_only() -> None:
    seen_models: list[str] = []

    class _LocalRecordingExecutor:
        async def call(
            self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
        ) -> Any:
            seen_models.append(model_id)
            from routellm.contracts import ProviderResult, Usage

            return ProviderResult(
                model_id=model_id,
                text="local ok",
                usage=Usage(input_tokens=8, output_tokens=2),
                latency_ms=10,
                finish_reason="stop",
                cost_usd=0.0,
            )

        async def get_health(self, model_id: str) -> dict[str, Any]:
            return {"model_id": model_id, "breaker_state": "closed"}

    client = TestClient(
        create_app(
            config_dir=ROOT / "config",
            analyzer=_SensitiveAnalyzer(),
            executor=_LocalRecordingExecutor(),
            redactor=None,
        )
    )
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "my email is a@b.com"}]},
    )
    assert resp.status_code == 200
    assert seen_models == ["local-s"]


@pytest.mark.asyncio
async def test_half_open_allows_only_single_probe() -> None:
    cfg = BreakerConfig(consecutive_failures=1, open_s=0, probe_successes=2)
    breaker = CircuitBreaker(config=cfg)
    await breaker.record_failure("ext-small", ErrorCode.TIMEOUT, latency_ms=10)

    # First allow transitions open -> half_open and claims the single probe slot
    assert await breaker.allow_request("ext-small") is True
    # Concurrent second request must wait while probe is in flight
    assert await breaker.allow_request("ext-small") is False
    # After probe finishes, another probe can run
    await breaker.record_success("ext-small", latency_ms=10)
    assert await breaker.allow_request("ext-small") is True


@respx.mock
@pytest.mark.asyncio
async def test_upstream_4xx_disables_model() -> None:
    cfg_store = ConfigStore(ROOT / "config")
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(401, text="invalid api key")
    )
    executor = OpenAICompatibleExecutor(cfg_store)
    res = await executor.call("ext-small", [Message(role="user", content="hi")], 64, 5.0)
    assert res.error == ErrorCode.UPSTREAM_4XX
    spec = next(m for m in cfg_store.current.models.models if m.id == "ext-small")
    assert spec.enabled is False
    await executor.aclose()


@pytest.mark.asyncio
async def test_batched_writer_survives_transient_flush_error() -> None:
    attempts = 0
    saved: list[Any] = []

    async def _flaky_flush(batch: list[Any]) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient db blip")
        saved.extend(batch)

    writer = AsyncBatchedWriter(flush_fn=_flaky_flush, batch_size=10, flush_interval_s=0.02)
    writer.start()
    writer.enqueue("item_1")
    await asyncio.sleep(0.08)
    await writer.shutdown()
    assert attempts >= 2
    assert saved == ["item_1"]


@pytest.mark.asyncio
async def test_flush_ordered_records_flushes_requests_before_dependents() -> None:
    from routellm.db.models import DecisionRecord, ModelCallRecord, RequestRecord
    from routellm.db.writer import flush_ordered_records

    ops: list[tuple[str, list[Any]]] = []

    class _FakeSession:
        def add_all(self, items: list[Any]) -> None:
            ops.append(("add_all", list(items)))

        async def flush(self) -> None:
            ops.append(("flush", []))

        async def commit(self) -> None:
            ops.append(("commit", []))

    req = RequestRecord(id="r1", tenant_id="t1", profile="balanced", status="ok")
    dec = DecisionRecord(id="d1", request_id="r1", trace={})
    call = ModelCallRecord(request_id="r1", hop=1, model_id="mock-s", started_at=None)  # type: ignore[arg-type]

    # Intentionally pass dependents before parent
    await flush_ordered_records(_FakeSession(), [dec, call, req])

    assert ops[0][0] == "add_all" and ops[0][1] == [req]
    assert ops[1][0] == "flush"
    assert ops[2][0] == "add_all" and ops[2][1] == [dec, call]
    assert ops[3][0] == "flush"
    assert ops[4][0] == "commit"
