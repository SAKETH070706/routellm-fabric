"""M4 evaluation adapter: optional Evaluator integration + basic M3 response validation."""

from __future__ import annotations

from dataclasses import dataclass

from routellm.cache.semantic_cache import SemanticCache
from routellm.contracts.models import (
    AnalysisResult,
    Evaluator,
    Message,
    ProviderResult,
    RouteRequest,
)


@dataclass(frozen=True)
class M4ValidationOutcome:
    """Result of evaluating response eligibility for return and caching."""

    accepted: bool
    confidence: float
    reasons: list[str]


class M4EvaluationAdapter:
    """Integrates optionally with M4 Evaluator without duplicating M4's full gate/judge."""

    def __init__(
        self,
        evaluator: Evaluator | None = None,
        semantic_cache: SemanticCache | None = None,
    ) -> None:
        self._evaluator = evaluator
        self._semantic_cache = semantic_cache

    async def validate_response(
        self,
        req: RouteRequest,
        analysis: AnalysisResult,
        response_text: str,
        model_id: str,
        q_hat: float = 0.85,
    ) -> M4ValidationOutcome:
        if self._evaluator is not None:
            gate_res = await self._evaluator.gate(
                req,
                analysis,
                ProviderResult(model_id=model_id, text=response_text),
                q_hat,
            )
            return M4ValidationOutcome(
                accepted=gate_res.accept,
                confidence=gate_res.confidence,
                reasons=list(gate_res.reasons),
            )

        # Standalone lightweight M3 sanity check when M4 is absent
        reasons: list[str] = []
        if not response_text or not response_text.strip():
            reasons.append("EMPTY")
        return M4ValidationOutcome(
            accepted=len(reasons) == 0,
            confidence=q_hat if not reasons else 0.2,
            reasons=reasons,
        )

    async def ingest_quality_feedback(
        self,
        tenant_id: str,
        cache_key: str,
        accepted: bool,
        score: float,
    ) -> bool:
        """Allow M4 online evaluation to demote or evict low-quality cached entries."""
        if self._semantic_cache is None:
            return False
        return await self._semantic_cache.apply_quality_feedback(
            tenant_id=tenant_id,
            key=cache_key,
            accepted=accepted,
            score=score,
        )

    def build_probe_request(self, tenant_id: str, prompt: str) -> RouteRequest:
        return RouteRequest(
            request_id="m4_probe",
            tenant_id=tenant_id,
            messages=[Message(role="user", content=prompt)],
            max_output_tokens=512,
            deadline_ms=None,
        )
