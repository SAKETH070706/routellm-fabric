"""Chaos test verifying >= 99% success rate during a simulated provider outage (NFR-4)."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx
from fastapi.testclient import TestClient

from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.providers import OpenAICompatibleExecutor

ROOT = Path(__file__).resolve().parents[2]


@respx.mock
def test_chaos_provider_outage_maintains_99_percent_success() -> None:
    cfg_store = ConfigStore(ROOT / "config")
    executor = OpenAICompatibleExecutor(cfg_store)

    # Primary Groq endpoint is completely down (HTTP 503 outage)
    respx.post("https://api.groq.com/openai/v1/chat/completions").mock(
        return_value=httpx.Response(503, text="service unavailable")
    )
    # Lateral Gemini endpoint is healthy
    respx.post("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": "ok via lateral fallback"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 5},
            },
        )
    )

    client = TestClient(create_app(config_dir=ROOT / "config", executor=executor))
    total = 30
    successes = 0
    for i in range(total):
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "auto", "messages": [{"role": "user", "content": f"ping {i}"}]},
        )
        if resp.status_code == 200:
            successes += 1

    success_rate = successes / total
    assert success_rate >= 0.99, f"Chaos success rate {success_rate:.2%} < 99%"
