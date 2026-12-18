"""OpenAI-compatible provider executor with resilience and error taxonomy (Sections 6.5, 14.2)."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from typing import Any

import httpx

from routellm.contracts.models import ErrorCode, Message, ModelSpec, ProviderResult, Usage
from routellm.gateway.config import ConfigStore
from routellm.providers.breaker import CircuitBreaker
from routellm.providers.mock import MockProvider
from routellm.router.engine import estimate_cost_usd

logger = logging.getLogger(__name__)


class OpenAICompatibleExecutor:
    """Implements Executor Protocol over OpenAI-compatible HTTP endpoints + MockProvider."""

    def __init__(
        self,
        config_store: ConfigStore,
        breaker: CircuitBreaker | None = None,
        mock_provider: MockProvider | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config_store = config_store
        self._breaker = breaker or CircuitBreaker(config_store.current.policies.breaker)
        self._mock = mock_provider or MockProvider()
        self._client = http_client

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20)
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return await self._breaker.get_health(model_id)

    async def call(
        self,
        model_id: str,
        messages: list[Message],
        max_output_tokens: int,
        timeout_s: float,
    ) -> ProviderResult:
        try:
            return await self._call_inner(model_id, messages, max_output_tokens, timeout_s)
        except Exception as exc:  # pragma: no cover - defensive guarantee: call() never raises
            return ProviderResult(
                model_id=model_id,
                error=ErrorCode.NETWORK,
                error_detail=str(exc),
            )

    async def _call_inner(
        self,
        model_id: str,
        messages: list[Message],
        max_output_tokens: int,
        timeout_s: float,
    ) -> ProviderResult:
        spec_map: dict[str, ModelSpec] = {
            m.id: m for m in self._config_store.current.models.models
        }
        spec = spec_map.get(model_id)
        if spec is None or not spec.enabled:
            return ProviderResult(
                model_id=model_id,
                error=ErrorCode.UPSTREAM_4XX,
                error_detail=f"Unknown or disabled model: {model_id}",
            )

        if not await self._breaker.allow_request(model_id):
            return ProviderResult(
                model_id=model_id,
                error=ErrorCode.CIRCUIT_OPEN,
                error_detail="Circuit breaker is open",
            )

        bounded_max_out = min(max_output_tokens, spec.max_output)
        effective_timeout = min(timeout_s, spec.timeout_s)

        if spec.provider == "mock":
            res = await self._mock.call(spec, messages, bounded_max_out, effective_timeout)
            if res.error is None:
                await self._breaker.record_success(model_id, res.latency_ms, res.ttft_ms)
            else:
                await self._breaker.record_failure(model_id, res.error, res.latency_ms)
            return res

        if spec.provider == "aihorde":
            res = await self._call_aihorde(spec, messages, bounded_max_out, effective_timeout)
            if res.error is None:
                await self._breaker.record_success(model_id, res.latency_ms, res.ttft_ms)
            else:
                if res.error == ErrorCode.UPSTREAM_4XX:
                    spec.enabled = False
                    logger.error(
                        "Disabling model %s after UPSTREAM_4XX config/auth error", model_id
                    )
                await self._breaker.record_failure(model_id, res.error, res.latency_ms)
            return res

        base_url = (spec.base_url or "https://api.openai.com/v1").rstrip("/")
        url = f"{base_url}/chat/completions"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if spec.api_key_env:
            api_key = os.environ.get(spec.api_key_env, "")
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

        payload = {
            "model": spec.vendor_model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": bounded_max_out,
        }

        deadline = time.perf_counter() + effective_timeout
        max_attempts = 2
        last_result: ProviderResult | None = None

        for attempt in range(max_attempts):
            rem_s = deadline - time.perf_counter()
            if rem_s <= 0.05:
                last_result = ProviderResult(
                    model_id=model_id,
                    error=ErrorCode.TIMEOUT,
                    error_detail="Deadline exceeded before retry",
                )
                break

            t0 = time.perf_counter()
            result, retry_delay_s = await self._single_http_call(
                spec=spec,
                url=url,
                headers=headers,
                payload=payload,
                messages=messages,
                timeout_s=rem_s,
            )
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            result.latency_ms = elapsed_ms
            last_result = result

            if result.error is None:
                await self._breaker.record_success(model_id, elapsed_ms)
                return result

            can_retry = attempt == 0 and retry_delay_s is not None and (
                deadline - time.perf_counter() > retry_delay_s + 0.1
            )
            if not can_retry:
                break
            await asyncio.sleep(retry_delay_s)  # type: ignore[arg-type]

        assert last_result is not None
        assert last_result.error is not None
        if last_result.error == ErrorCode.UPSTREAM_4XX:
            spec.enabled = False
            logger.error("Disabling model %s after UPSTREAM_4XX config/auth error", model_id)
        await self._breaker.record_failure(model_id, last_result.error, last_result.latency_ms)
        return last_result

    async def _call_aihorde(
        self,
        spec: ModelSpec,
        messages: list[Message],
        max_output_tokens: int,
        timeout_s: float,
    ) -> ProviderResult:
        """Execute a text generation request via AI Horde's async submit + poll API."""
        client = self._get_client()
        base_url = (spec.base_url or "https://aihorde.net/api/v2").rstrip("/")
        api_key = os.environ.get(spec.api_key_env, "") if spec.api_key_env else ""
        if not api_key:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.UPSTREAM_4XX,
                error_detail="Missing AI_HORDE_API_KEY",
            )

        role_prefix = {"system": "System", "user": "User", "assistant": "Assistant"}
        prompt_parts = [
            f"{role_prefix.get(m.role, 'User')}: {m.content.strip()}"
            for m in messages
            if m.content.strip()
        ]
        formatted_prompt = "\n\n".join(prompt_parts) + "\n\nAssistant:"

        headers = {
            "Content-Type": "application/json",
            "apikey": api_key,
            "Client-Agent": "routellm-fabric:0.1.0",
        }
        payload = {
            "prompt": formatted_prompt,
            "params": {
                "max_length": min(max_output_tokens, 512),
                "max_context_length": min(spec.ctx_window, 8192),
                "temperature": 0.4,
                "stop_sequence": ["\nUser:", "\nSystem:", "<|eot_id|>", "<end_of_turn>"],
            },
            "models": [spec.vendor_model],
        }

        t0 = time.perf_counter()
        deadline = t0 + timeout_s
        try:
            submit_timeout = httpx.Timeout(min(10.0, timeout_s), connect=min(3.0, timeout_s))
            submit_resp = await client.post(
                f"{base_url}/generate/text/async",
                headers=headers,
                json=payload,
                timeout=submit_timeout,
            )
        except httpx.TimeoutException as exc:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.TIMEOUT,
                error_detail=str(exc),
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
        except httpx.HTTPError as exc:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.NETWORK,
                error_detail=str(exc),
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        if submit_resp.status_code == 429:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.RATE_LIMITED,
                error_detail=f"HTTP 429: {submit_resp.text[:200]}",
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
        if 400 <= submit_resp.status_code < 500:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.UPSTREAM_4XX,
                error_detail=f"HTTP {submit_resp.status_code}: {submit_resp.text[:200]}",
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )
        if submit_resp.status_code >= 500:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.UPSTREAM_5XX,
                error_detail=f"HTTP {submit_resp.status_code}",
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        try:
            gen_id = str(submit_resp.json()["id"])
        except Exception as exc:
            return ProviderResult(
                model_id=spec.id,
                error=ErrorCode.INVALID_RESPONSE,
                error_detail=f"Malformed AI Horde submit response: {exc}",
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        status_url = f"{base_url}/generate/text/status/{gen_id}"
        while time.perf_counter() < deadline:
            rem = deadline - time.perf_counter()
            if rem <= 0.05:
                break
            await asyncio.sleep(min(1.0, max(0.1, rem - 0.05)))
            rem = deadline - time.perf_counter()
            if rem <= 0.05:
                break
            try:
                poll_resp = await client.get(
                    status_url,
                    headers={"Client-Agent": "routellm-fabric:0.1.0"},
                    timeout=httpx.Timeout(min(8.0, rem), connect=min(3.0, rem)),
                )
                if poll_resp.status_code >= 500:
                    continue
                status_data = poll_resp.json()
            except httpx.TimeoutException:
                continue
            except Exception as exc:
                return ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.NETWORK,
                    error_detail=str(exc),
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )

            if status_data.get("faulted") or status_data.get("is_possible") is False:
                return ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.UPSTREAM_5XX,
                    error_detail="AI Horde generation faulted or has no eligible worker",
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            if status_data.get("done"):
                gens = status_data.get("generations") or []
                content = str(gens[0].get("text", "")).strip() if gens else ""
                if not content:
                    return ProviderResult(
                        model_id=spec.id,
                        error=ErrorCode.INVALID_RESPONSE,
                        error_detail="AI Horde returned empty generation text",
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                    )
                in_tok = max(1, sum(len(m.content) for m in messages) // 4)
                out_tok = max(1, len(content) // 4)
                cost = estimate_cost_usd(spec, in_tok, out_tok)
                return ProviderResult(
                    model_id=spec.id,
                    text=content,
                    usage=Usage(input_tokens=in_tok, output_tokens=out_tok),
                    finish_reason="stop",
                    error=None,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    cost_usd=round(cost, 8),
                )

        return ProviderResult(
            model_id=spec.id,
            error=ErrorCode.TIMEOUT,
            error_detail="AI Horde generation timed out waiting for worker",
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def _single_http_call(
        self,
        spec: ModelSpec,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        messages: list[Message],
        timeout_s: float,
    ) -> tuple[ProviderResult, float | None]:
        client = self._get_client()
        timeout = httpx.Timeout(timeout_s, connect=min(3.0, timeout_s))
        try:
            resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
        except httpx.TimeoutException as exc:
            return (
                ProviderResult(
                    model_id=spec.id, error=ErrorCode.TIMEOUT, error_detail=str(exc)
                ),
                None,
            )
        except httpx.HTTPError as exc:
            return (
                ProviderResult(
                    model_id=spec.id, error=ErrorCode.NETWORK, error_detail=str(exc)
                ),
                0.1,
            )

        if resp.status_code == 429:
            retry_after_raw = resp.headers.get("Retry-After")
            retry_delay: float | None = None
            if retry_after_raw is not None:
                try:
                    val = float(retry_after_raw)
                    if 0.0 <= val <= 1.0:
                        retry_delay = val
                except ValueError:
                    retry_delay = None
            return (
                ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.RATE_LIMITED,
                    error_detail=f"HTTP 429: {resp.text[:200]}",
                ),
                retry_delay,
            )

        if 500 <= resp.status_code < 600:
            jitter = random.uniform(0.2, 0.4)
            return (
                ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.UPSTREAM_5XX,
                    error_detail=f"HTTP {resp.status_code}",
                ),
                jitter,
            )

        if 400 <= resp.status_code < 500:
            return (
                ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.UPSTREAM_4XX,
                    error_detail=f"HTTP {resp.status_code}: {resp.text[:200]}",
                ),
                None,
            )

        try:
            data = resp.json()
            choice = data["choices"][0]
            finish_reason = choice.get("finish_reason")
            if finish_reason == "content_filter":
                return (
                    ProviderResult(
                        model_id=spec.id,
                        error=ErrorCode.CONTENT_FILTERED,
                        error_detail="Upstream content filter triggered",
                        finish_reason=finish_reason,
                    ),
                    None,
                )
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("content is not a string")
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            return (
                ProviderResult(
                    model_id=spec.id,
                    error=ErrorCode.INVALID_RESPONSE,
                    error_detail=f"Malformed provider JSON: {exc}",
                ),
                None,
            )

        raw_usage = data.get("usage")
        if isinstance(raw_usage, dict) and "prompt_tokens" in raw_usage:
            in_tok = int(raw_usage.get("prompt_tokens", 0))
            out_tok = int(raw_usage.get("completion_tokens", 0))
        else:
            in_tok = max(1, sum(len(m.content) for m in messages) // 4)
            out_tok = max(1, len(content) // 4)

        cost = estimate_cost_usd(spec, in_tok, out_tok)
        return (
            ProviderResult(
                model_id=spec.id,
                text=content,
                usage=Usage(input_tokens=in_tok, output_tokens=out_tok),
                finish_reason=finish_reason,
                error=None,
                cost_usd=round(cost, 8),
            ),
            None,
        )
