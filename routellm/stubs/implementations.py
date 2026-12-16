"""Deterministic stub implementations for all RouteLLM Fabric Protocols."""

from __future__ import annotations

from typing import Any, Literal

from routellm.contracts.models import (
    AnalysisResult,
    Candidate,
    Features,
    GateResult,
    Message,
    PrivacyClass,
    ProviderResult,
    RiskReport,
    RouteDecision,
    RouteRequest,
    TaskClass,
    TenantState,
    ToolResult,
    Usage,
)


class StubGuard:
    """Deterministic in-memory stub for M5 Guard."""

    def __init__(self) -> None:
        self._reservations: dict[tuple[str, str, int], float] = {}

    async def screen(self, req: RouteRequest) -> RiskReport:
        return RiskReport(injection_score=0.0, abuse_score=0.0, flags=[], action="allow")

    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool:
        key = (tenant_id, request_id, hop)
        if key in self._reservations:
            return True
        if usd < 0:
            return False
        self._reservations[key] = usd
        return True

    async def settle(self, tenant_id: str, request_id: str, hop: int, actual_usd: float) -> None:
        self._reservations.pop((tenant_id, request_id, hop), None)

    async def check_output(self, req: RouteRequest, text: str) -> list[str]:
        return []


class StubAnalyzer:
    """Deterministic stub for M3 Analyzer."""

    async def analyze(self, req: RouteRequest) -> AnalysisResult:
        total_chars = sum(len(m.content) for m in req.messages)
        est_tokens = max(1, total_chars // 4)
        features = Features(n_chars=total_chars, est_input_tokens=est_tokens)
        return AnalysisResult(
            features=features,
            difficulty=0.25,
            task_class=TaskClass.QA_SIMPLE,
            intent="general_qa",
            privacy=PrivacyClass.PUBLIC,
            pii_spans=[],
            needs_tools=[],
            est_output_tokens=min(128, req.max_output_tokens),
            analyzer_version="stub-v1",
        )


class StubTool:
    """Deterministic stub for M3 Tool."""

    def __init__(self, name: str = "calculator") -> None:
        self.name = name

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        return ToolResult(tool=self.name, ok=True, output="42", untrusted=True, cost_usd=0.0)


class StubCapabilityStore:
    """Deterministic in-memory stub for M4 CapabilityStore."""

    def __init__(self) -> None:
        self._degraded: set[tuple[str, str]] = set()
        self._counts: dict[tuple[str, str, str], tuple[float, float, int]] = {}

    async def q_hat(self, model_id: str, task_class: str, bucket: str) -> tuple[float, int]:
        alpha, beta, n_obs = self._counts.get((model_id, task_class, bucket), (9.0, 1.0, 10))
        return alpha / (alpha + beta), n_obs

    async def is_degraded(self, model_id: str, task_class: str) -> bool:
        return (model_id, task_class) in self._degraded

    async def update(
        self, model_id: str, task_class: str, bucket: str, success: bool, weight: float = 1.0
    ) -> None:
        alpha, beta, n_obs = self._counts.get((model_id, task_class, bucket), (9.0, 1.0, 0))
        if success:
            alpha += weight
        else:
            beta += weight
        self._counts[(model_id, task_class, bucket)] = (alpha, beta, n_obs + 1)


class StubRouter:
    """Deterministic stub for M1 Router."""

    async def decide(
        self, req: RouteRequest, analysis: AnalysisResult, tenant: TenantState
    ) -> RouteDecision:
        candidates = [
            Candidate(
                model_id="mock-s",
                q_hat=0.90,
                cost_est=0.0001,
                cost_worst=0.0005,
                latency_est_ms=150,
                utility=0.75,
            ),
            Candidate(
                model_id="ext-medium",
                q_hat=0.95,
                cost_est=0.0005,
                cost_worst=0.0020,
                latency_est_ms=400,
                utility=0.60,
            ),
        ]
        return RouteDecision(
            decision_id=f"dec_{req.request_id}",
            request_id=req.request_id,
            ranked=candidates,
            rejected=[],
            chosen_model_id=candidates[0].model_id,
            below_floor=False,
            relaxed=[],
            explore=False,
            router_version="stub-r1.0",
            policy_version="stub-p3",
        )

    async def next_candidate(
        self,
        decision: RouteDecision,
        failed: list[ProviderResult],
        reason: Literal["error", "quality"],
        remaining_ms: int | None,
        remaining_usd: float,
    ) -> str | None:
        tried = {res.model_id for res in failed}
        for candidate in decision.ranked:
            if candidate.model_id not in tried and candidate.cost_worst <= remaining_usd:
                if remaining_ms is None or candidate.latency_est_ms <= remaining_ms:
                    return candidate.model_id
        return None


class StubExecutor:
    """Deterministic stub for M2 Executor."""

    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult:
        prompt_text = messages[-1].content if messages else ""
        in_tokens = max(1, len(prompt_text) // 4)
        out_tokens = min(32, max_output_tokens)
        return ProviderResult(
            model_id=model_id,
            text=f"[stub:{model_id}] ok",
            usage=Usage(input_tokens=in_tokens, output_tokens=out_tokens),
            latency_ms=25,
            ttft_ms=10,
            finish_reason="stop",
            error=None,
            cost_usd=0.00001,
        )

    async def get_health(self, model_id: str) -> dict[str, Any]:
        return {"model_id": model_id, "breaker_state": "closed", "error_rate": 0.0}


class StubEvaluator:
    """Deterministic stub for M4 Evaluator."""

    async def gate(
        self, req: RouteRequest, analysis: AnalysisResult, result: ProviderResult, q_hat: float
    ) -> GateResult:
        if not result.text.strip():
            return GateResult(accept=False, confidence=min(q_hat, 0.3), reasons=["EMPTY"])
        return GateResult(accept=True, confidence=q_hat, reasons=[])
