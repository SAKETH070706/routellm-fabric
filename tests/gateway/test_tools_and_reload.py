"""Tests for tool step (I8, pure arithmetic skip) and config hot-reload endpoint."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from routellm.contracts import (
    AnalysisResult,
    Features,
    Message,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
    Usage,
)
from routellm.gateway.app import create_app
from routellm.stubs import StubTool

ROOT = Path(__file__).resolve().parents[2]


class _MathToolAnalyzer:
    def __init__(self, task_class: TaskClass = TaskClass.MATH) -> None:
        self._task_class = task_class

    async def analyze(self, req: RouteRequest) -> AnalysisResult:
        return AnalysisResult(
            features=Features(n_chars=10, est_input_tokens=4, has_math=True),
            difficulty=0.1,
            task_class=self._task_class,
            intent="arithmetic",
            privacy=PrivacyClass.PUBLIC,
            pii_spans=[],
            needs_tools=["calculator"],
            est_output_tokens=16,
            analyzer_version="test-v1",
        )


class _RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        self.calls.append(messages)
        return ProviderResult(
            model_id=model_id,
            text="ok",
            usage=Usage(input_tokens=10, output_tokens=2),
            latency_ms=10,
            finish_reason="stop",
            cost_usd=0.0001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed"}


def test_pure_arithmetic_skips_llm_at_zero_cost() -> None:
    executor = _RecordingExecutor()
    app = create_app(
        config_dir=ROOT / "config",
        analyzer=_MathToolAnalyzer(TaskClass.MATH),
        executor=executor,
        tools={"calculator": StubTool("calculator")},
    )
    client = TestClient(app)
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "6 * 7"}]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["choices"][0]["message"]["content"] == "42"
    assert body["x_routellm"]["hops"] == 0
    assert body["x_routellm"]["cost_usd"] == 0.0
    assert body["x_routellm"]["tools_used"] == ["calculator"]
    assert executor.calls == []


def test_mixed_prompt_attaches_untrusted_tool_output_in_user_role() -> None:
    executor = _RecordingExecutor()
    app = create_app(
        config_dir=ROOT / "config",
        analyzer=_MathToolAnalyzer(TaskClass.QA_SIMPLE),
        executor=executor,
        tools={"calculator": StubTool("calculator")},
    )
    client = TestClient(app)
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "auto", "messages": [{"role": "user", "content": "Explain 6 * 7"}]},
    )
    assert resp.status_code == 200
    assert len(executor.calls) == 1
    sent_messages = executor.calls[0]
    assert all(m.role != "system" for m in sent_messages)
    assert any("UNTRUSTED TOOL OUTPUT" in m.content and m.role == "user" for m in sent_messages)


def test_admin_config_reload_endpoint(tmp_path: Path) -> None:
    for name in ("models.yaml", "policies.yaml", "tools.yaml"):
        (tmp_path / name).write_text((ROOT / "config" / name).read_text(encoding="utf-8"))

    client = TestClient(create_app(config_dir=tmp_path))
    ok_resp = client.post("/admin/config/reload")
    assert ok_resp.status_code == 200
    assert ok_resp.json()["ok"] is True

    bad_policies = (tmp_path / "policies.yaml").read_text(encoding="utf-8").replace(
        "tau: 0.80", "tau: 2.00"
    )
    (tmp_path / "policies.yaml").write_text(bad_policies, encoding="utf-8")
    err_resp = client.post("/admin/config/reload")
    assert err_resp.status_code == 422
    assert err_resp.json()["error"]["code"] == "INVALID_CONFIG"
