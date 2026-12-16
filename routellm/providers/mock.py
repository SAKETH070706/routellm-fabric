"""Deterministic MockProvider and /admin/mock/control router (Section 14.2)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel, Field

from routellm.contracts.models import ErrorCode, Message, ModelSpec, ProviderResult, Usage
from routellm.router.engine import estimate_cost_usd


@dataclass
class MockModelConfig:
    latency_ms: int = 25
    failure_rate: float = 0.0
    failure_code: ErrorCode = ErrorCode.UPSTREAM_5XX
    quality: float = 0.95
    outage: bool = False
    output_tokens: int = 32


class MockControlRequest(BaseModel):
    model_id: str
    outage: bool | None = None
    latency_ms: int | None = Field(None, ge=0, le=60000)
    failure_rate: float | None = Field(None, ge=0.0, le=1.0)
    failure_code: ErrorCode | None = None
    quality: float | None = Field(None, ge=0.0, le=1.0)


class MockProvider:
    """Seeded deterministic mock provider for CI, chaos, load, and drift demos."""

    def __init__(self, seed: int = 42, gold_file: Path | None = None) -> None:
        self._rng = random.Random(seed)
        self._configs: dict[str, MockModelConfig] = {}
        self._gold_answers: dict[str, str] = {}
        if gold_file is not None and gold_file.exists():
            raw = json.loads(gold_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._gold_answers = {str(k): str(v) for k, v in raw.items()}

    def get_config(self, model_id: str) -> MockModelConfig:
        if model_id not in self._configs:
            self._configs[model_id] = MockModelConfig()
        return self._configs[model_id]

    def update_config(self, req: MockControlRequest) -> MockModelConfig:
        cfg = self.get_config(req.model_id)
        if req.outage is not None:
            cfg.outage = req.outage
        if req.latency_ms is not None:
            cfg.latency_ms = req.latency_ms
        if req.failure_rate is not None:
            cfg.failure_rate = req.failure_rate
        if req.failure_code is not None:
            cfg.failure_code = req.failure_code
        if req.quality is not None:
            cfg.quality = req.quality
        return cfg

    async def call(
        self,
        spec: ModelSpec,
        messages: list[Message],
        max_output_tokens: int,
        timeout_s: float,
    ) -> ProviderResult:
        cfg = self.get_config(spec.id)
        if cfg.latency_ms > 0:
            sleep_s = min(cfg.latency_ms / 1000.0, timeout_s)
            await asyncio.sleep(sleep_s)
            if cfg.latency_ms / 1000.0 > timeout_s:
                return ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.TIMEOUT,
                    error_detail="mock simulated timeout",
                    latency_ms=int(timeout_s * 1000),
                )

        if cfg.outage or (cfg.failure_rate > 0 and self._rng.random() < cfg.failure_rate):
            return ProviderResult(
                model_id=spec.id,
                error=cfg.failure_code,
                error_detail="mock simulated failure",
                latency_ms=cfg.latency_ms,
            )

        raw_user_msg = next((m.content for m in reversed(messages) if m.role == "user"), "")
        in_tokens = max(1, len(raw_user_msg) // 4)
        out_tokens = min(cfg.output_tokens, max_output_tokens)
        cost = estimate_cost_usd(spec, in_tokens, out_tokens)

        good_answer = self._rng.random() <= cfg.quality
        if os.environ.get("MOCK_BENCH") == "1" and self._gold_answers:
            msg_hash = hashlib.sha256(raw_user_msg.encode("utf-8")).hexdigest()
            gold = self._gold_answers.get(msg_hash)
            if gold is not None:
                text = gold if good_answer else f"Incorrect answer for {msg_hash[:8]}"
            else:
                text = f"[mock:{spec.id}] ok" if good_answer else "[mock] uncertain"
        else:
            text = (
                f"[mock:{spec.id}] Deterministic response for: {raw_user_msg[:40]}"
                if good_answer
                else ""
            )

        return ProviderResult(
            model_id=spec.id,
            text=text,
            usage=Usage(input_tokens=in_tokens, output_tokens=out_tokens),
            latency_ms=cfg.latency_ms,
            ttft_ms=max(1, cfg.latency_ms // 3),
            finish_reason="stop",
            error=None,
            cost_usd=round(cost, 8),
        )


def build_mock_control_router(mock_provider: MockProvider) -> APIRouter:
    """Export FastAPI APIRouter for M1 to mount in gateway/."""
    router = APIRouter(tags=["mock"])

    @router.post("/admin/mock/control")
    async def mock_control(body: MockControlRequest) -> dict[str, object]:
        cfg = mock_provider.update_config(body)
        return {
            "ok": True,
            "model_id": body.model_id,
            "outage": cfg.outage,
            "latency_ms": cfg.latency_ms,
            "failure_rate": cfg.failure_rate,
            "failure_code": cfg.failure_code.value,
            "quality": cfg.quality,
        }

    return router
