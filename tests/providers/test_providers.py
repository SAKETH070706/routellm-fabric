"""Unit and respx tests for M2 providers, error taxonomy, MockProvider, and CircuitBreaker."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routellm.contracts import ErrorCode, Executor, Message
from routellm.gateway.config import BreakerConfig, ConfigStore
from routellm.providers import (
    CircuitBreaker,
    MockProvider,
    OpenAICompatibleExecutor,
    build_mock_control_router,
)

ROOT = Path(__file__).resolve().parents[2]


def test_executor_satisfies_protocol() -> None:
    executor = OpenAICompatibleExecutor(ConfigStore(ROOT / "config"))
    assert isinstance(executor, Executor)


@pytest.mark.asyncio
async def test_mock_provider_deterministic_and_bench_gold_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompt = "What is 2 + 2?"
    msg_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    gold_file = tmp_path / "gold.json"
    gold_file.write_text(json.dumps({msg_hash: "4"}), encoding="utf-8")

    monkeypatch.setenv("MOCK_BENCH", "1")
    mock = MockProvider(seed=123, gold_file=gold_file)
    executor = OpenAICompatibleExecutor(ConfigStore(ROOT / "config"), mock_provider=mock)

    res = await executor.call("mock-s", [Message(role="user", content=prompt)], 128, 5.0)
    assert res.error is None
    assert res.text == "4"
    assert res.cost_usd > 0.0


def test_mock_control_router_triggers_outage() -> None:
    mock = MockProvider(seed=1)
    app = FastAPI()
    app.include_router(build_mock_control_router(mock))
    client = TestClient(app)

    resp = client.post("/admin/mock/control", json={"model_id": "mock-s", "outage": True})
    assert resp.status_code == 200
    assert resp.json()["outage"] is True
    assert mock.get_config("mock-s").outage is True


@pytest.mark.asyncio
async def test_circuit_breaker_opens_after_consecutive_failures() -> None:
    cfg = BreakerConfig(consecutive_failures=3, open_s=30, probe_successes=2)
    breaker = CircuitBreaker(config=cfg)
    assert await breaker.allow_request("ext-small") is True

    for _ in range(3):
        await breaker.record_failure("ext-small", ErrorCode.TIMEOUT, latency_ms=100)

    assert await breaker.allow_request("ext-small") is False
    health = await breaker.get_health("ext-small")
    assert health["breaker_state"] == "open"


@respx.mock
@pytest.mark.asyncio
async def test_openai_compat_success_and_error_taxonomy() -> None:
    cfg_store = ConfigStore(ROOT / "config")
    url = "https://api.groq.com/openai/v1/chat/completions"

    # 1. Success with usage
    respx.post(url).mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )
    )
    executor = OpenAICompatibleExecutor(cfg_store)
    ok_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert ok_res.error is None
    assert ok_res.text == "hello"
    assert ok_res.cost_usd > 0

    # 2. HTTP 429 -> RATE_LIMITED
    respx.post(url).mock(return_value=httpx.Response(429, text="rate limit"))
    rl_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert rl_res.error == ErrorCode.RATE_LIMITED

    # 3. HTTP 500 -> UPSTREAM_5XX (retries once then fails)
    respx.post(url).mock(return_value=httpx.Response(500, text="server error"))
    err5_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert err5_res.error == ErrorCode.UPSTREAM_5XX

    # 4. Malformed JSON -> INVALID_RESPONSE
    respx.post(url).mock(return_value=httpx.Response(200, json={"unexpected": []}))
    inv_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert inv_res.error == ErrorCode.INVALID_RESPONSE

    # 5. Content filter -> CONTENT_FILTERED
    respx.post(url).mock(
        return_value=httpx.Response(
            200,
            json={"choices": [{"message": {"content": ""}, "finish_reason": "content_filter"}]},
        )
    )
    cf_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert cf_res.error == ErrorCode.CONTENT_FILTERED

    # 6. Timeout -> TIMEOUT
    respx.post(url).mock(side_effect=httpx.ReadTimeout("timed out"))
    to_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert to_res.error == ErrorCode.TIMEOUT

    # 7. HTTP 401 -> UPSTREAM_4XX (run last since UPSTREAM_4XX disables the model)
    respx.post(url).mock(return_value=httpx.Response(401, text="bad key"))
    auth_res = await executor.call("ext-small", [Message(role="user", content="hi")], 128, 5.0)
    assert auth_res.error == ErrorCode.UPSTREAM_4XX
    await executor.aclose()
