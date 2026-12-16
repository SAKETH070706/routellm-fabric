"""End-to-end tests for FastAPI gateway + orchestrator + PolicyRouter + stubs."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from routellm.gateway.app import create_app

ROOT = Path(__file__).resolve().parents[2]


def _client() -> TestClient:
    return TestClient(create_app(config_dir=ROOT / "config"))


def test_health_and_models_endpoints() -> None:
    client = _client()
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json() == {"status": "ready"}
    models_resp = client.get("/v1/models")
    assert models_resp.status_code == 200
    assert len(models_resp.json()["data"]) >= 7


def test_chat_completions_three_demo_prompts() -> None:
    client = _client()
    prompts = [
        "What is Python?",
        "Explain microservices architecture with an example.",
        "Design a scalable distributed banking system.",
    ]
    for prompt in prompts:
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": prompt}]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["object"] == "chat.completion"
        assert body["choices"][0]["message"]["role"] == "assistant"
        assert "x_routellm" in body
        assert body["x_routellm"]["hops"] >= 1


def test_stream_unsupported_returns_400() -> None:
    client = _client()
    resp = client.post(
        "/v1/chat/completions",
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "STREAM_UNSUPPORTED"


def test_explain_and_feedback() -> None:
    client = _client()
    explain = client.post(
        "/v1/route/explain",
        json={"model": "auto:economy", "messages": [{"role": "user", "content": "2+2?"}]},
    )
    assert explain.status_code == 200
    assert explain.json()["decision"]["chosen_model_id"] is not None

    fb = client.post("/v1/feedback", json={"request_id": "req_1", "thumbs_up": True})
    assert fb.status_code == 200
    assert fb.json()["ok"] is True
