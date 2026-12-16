"""Locust load test for RouteLLM Fabric gateway (NFR-8)."""

from __future__ import annotations

from locust import HttpUser, between, task


class GatewayUser(HttpUser):
    wait_time = between(0.05, 0.2)

    @task(5)
    def chat_completion(self) -> None:
        self.client.post(
            "/v1/chat/completions",
            json={
                "model": "auto",
                "messages": [{"role": "user", "content": "What is Python?"}],
                "max_tokens": 64,
            },
        )

    @task(1)
    def health(self) -> None:
        self.client.get("/healthz")
