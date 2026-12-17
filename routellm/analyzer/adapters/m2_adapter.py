"""M2 provider adapter with explicit offline mock fallback (never hardcodes API keys)."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from routellm.analyzer.mock_response import MockResponseGenerator
from routellm.analyzer.schemas import M3AnalyzeResponse
from routellm.contracts.models import Executor, Message, PrivacyClass


@dataclass(frozen=True)
class ProviderCallOutput:
    """Unified provider call result returned to M3Pipeline."""

    text: str
    provider_used: str
    model_used: str
    is_mock_response: bool


class M2ProviderAdapter:
    """Adapts an M2 Executor (when available) with safe offline MockResponseGenerator fallback."""

    def __init__(
        self,
        executor: Executor | None = None,
        mock_generator: MockResponseGenerator | None = None,
        default_timeout_s: float = 10.0,
    ) -> None:
        self._executor = executor
        self._mock_gen = mock_generator or MockResponseGenerator()
        self._default_timeout_s = default_timeout_s

    def _select_model(self, analysis: M3AnalyzeResponse) -> str:
        if analysis.privacy.privacy_class == PrivacyClass.RESTRICTED:
            return "local-s"
        if analysis.complexity.complexity == "high":
            return "ext-medium"
        return "mock-s"

    def _has_credentials_for_external(self) -> bool:
        return bool(
            os.environ.get("GROQ_API_KEY")
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
        )

    async def generate(
        self,
        messages: list[Message],
        analysis: M3AnalyzeResponse,
        max_output_tokens: int,
        tool_outputs: dict[str, str] | None = None,
        preferred_model: str | None = None,
    ) -> ProviderCallOutput:
        """Call M2 Executor if configured and safe, else return explicitly labelled mock."""
        model_id = preferred_model or self._select_model(analysis)
        # Invariant I1: never send RESTRICTED to an external model
        if (
            analysis.privacy.privacy_class == PrivacyClass.RESTRICTED
            and not model_id.startswith("local")
        ):
            model_id = "local-s"

        if self._executor is not None:
            # Avoid making unauthenticated external network calls when keys are absent
            if model_id.startswith("mock") or (
                not model_id.startswith("local") and self._has_credentials_for_external()
            ):
                try:
                    res = await asyncio.wait_for(
                        self._executor.call(
                            model_id,
                            messages,
                            max_output_tokens,
                            self._default_timeout_s,
                        ),
                        timeout=self._default_timeout_s + 1.0,
                    )
                    if res.error is None and res.text.strip():
                        return ProviderCallOutput(
                            text=res.text,
                            provider_used="m2_executor",
                            model_used=res.model_id,
                            is_mock_response=model_id.startswith("mock"),
                        )
                except Exception:
                    pass

        text = self._mock_gen.generate(analysis, tool_outputs=tool_outputs)
        return ProviderCallOutput(
            text=text,
            provider_used="m3_offline_mock",
            model_used="mock-offline",
            is_mock_response=True,
        )
