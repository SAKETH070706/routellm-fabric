"""Frozen v1 data schemas and Protocol interfaces (Section 9 of docs/BLUEPRINT.md)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class TaskClass(StrEnum):
    QA_SIMPLE = "qa_simple"
    SUMMARIZE = "summarize"
    EXTRACT = "extract"
    CLASSIFY = "classify"
    REWRITE = "rewrite"
    CODE = "code"
    MATH = "math"
    REASONING = "reasoning"
    PLANNING_DESIGN = "planning_design"
    CHAT = "chat"
    OTHER = "other"


class PrivacyClass(StrEnum):
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    SENSITIVE = "SENSITIVE"
    RESTRICTED = "RESTRICTED"


class PolicyProfile(StrEnum):
    ECONOMY = "economy"
    BALANCED = "balanced"
    QUALITY = "quality"
    REALTIME = "realtime"


class ErrorCode(StrEnum):
    TIMEOUT = "TIMEOUT"
    RATE_LIMITED = "RATE_LIMITED"
    UPSTREAM_5XX = "UPSTREAM_5XX"
    UPSTREAM_4XX = "UPSTREAM_4XX"
    CONTENT_FILTERED = "CONTENT_FILTERED"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    NETWORK = "NETWORK"
    CIRCUIT_OPEN = "CIRCUIT_OPEN"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    PRIVACY_BLOCKED = "PRIVACY_BLOCKED"
    NO_CAPABLE_MODEL = "NO_CAPABLE_MODEL"
    INJECTION_BLOCKED = "INJECTION_BLOCKED"
    ABUSE_BLOCKED = "ABUSE_BLOCKED"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    UNAVAILABLE = "UNAVAILABLE"


class Message(BaseModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str
    images: list[str] = Field(default_factory=list)


class RouteRequest(BaseModel):
    request_id: str
    tenant_id: str
    messages: list[Message]
    profile: PolicyProfile = PolicyProfile.BALANCED
    max_output_tokens: int = Field(512, ge=1, le=4096)
    deadline_ms: int | None = Field(None, ge=200)
    allow_tools: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class TenantState(BaseModel):
    tenant_id: str
    remaining_usd: float
    per_request_cap_usd: float
    premium_share_ok: bool = True
    privacy_policy: Literal["redact_then_external", "local_only"] = "redact_then_external"


class Features(BaseModel):
    n_chars: int
    est_input_tokens: int
    has_code: bool = False
    has_math: bool = False
    n_constraints: int = 0
    n_questions: int = 0
    multistep_cues: int = 0
    language: str = "en"
    compress_ratio: float = 1.0  # zlib compressed/raw; very low means repetitive


class PiiSpan(BaseModel):
    kind: str
    start: int
    end: int  # offsets only; never store the matched text


class RiskReport(BaseModel):
    injection_score: float = 0.0
    abuse_score: float = 0.0
    flags: list[str] = Field(default_factory=list)
    action: Literal["allow", "flag", "block"] = "allow"


class AnalysisResult(BaseModel):
    features: Features
    difficulty: float = Field(ge=0.0, le=1.0)
    task_class: TaskClass
    intent: str
    privacy: PrivacyClass
    pii_spans: list[PiiSpan] = Field(default_factory=list)
    needs_tools: list[str] = Field(default_factory=list)
    est_output_tokens: int
    analyzer_version: str


class ModelSpec(BaseModel):
    id: str                      # our alias, e.g. 'ext-small'
    provider: str                # openai | gemini | groq | ollama | mock
    vendor_model: str            # exact vendor string, set from provider docs
    tier: Literal["S", "M", "L"]
    locality: Literal["external", "local"]
    price_in_per_mtok: float     # reference USD per 1M input tokens
    price_out_per_mtok: float
    ctx_window: int
    max_output: int
    supports_tools: bool = False
    supports_vision: bool = False
    timeout_s: float = 30.0
    enabled: bool = True
    base_url: str | None = None
    api_key_env: str | None = None
    priors: dict[str, list[float]] = Field(default_factory=dict)  # bucket -> [alpha, beta]


class Candidate(BaseModel):
    model_id: str
    q_hat: float
    cost_est: float
    cost_worst: float
    latency_est_ms: int
    utility: float


class Rejection(BaseModel):
    model_id: str
    # H1_HEALTH, H2_PRIVACY, H3_CAPABILITY, H4_BUDGET, H5_LATENCY, H6_PREMIUM, BELOW_FLOOR
    code: str
    detail: str = ""


class RouteDecision(BaseModel):
    decision_id: str
    request_id: str
    ranked: list[Candidate] = Field(default_factory=list)
    rejected: list[Rejection] = Field(default_factory=list)
    chosen_model_id: str | None = None
    below_floor: bool = False
    relaxed: list[str] = Field(default_factory=list)
    explore: bool = False
    router_version: str
    policy_version: str
    error: ErrorCode | None = None


class Usage(BaseModel):
    input_tokens: int
    output_tokens: int


class ProviderResult(BaseModel):
    model_id: str
    text: str = ""
    usage: Usage | None = None
    latency_ms: int = 0
    ttft_ms: int | None = None
    finish_reason: str | None = None
    error: ErrorCode | None = None
    error_detail: str = ""
    cost_usd: float = 0.0


class ToolResult(BaseModel):
    tool: str
    ok: bool
    output: str = ""
    untrusted: bool = True
    cost_usd: float = 0.0


class GateResult(BaseModel):
    accept: bool
    confidence: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)


class JudgeResult(BaseModel):
    request_id: str
    model_id: str
    score: float
    accepted: bool
    method: Literal["objective", "judge", "human"]
    judge_model_id: str | None = None
    judge_cost_usd: float = 0.0
    hallucination_flag: bool = False


class RouteMeta(BaseModel):
    decision_id: str
    model_id: str
    tier: str
    cost_usd: float
    baseline_cost_usd: float
    savings_usd: float
    latency_ms: int
    hops: int
    cache_hit: bool = False
    flags: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)


class RouteResponse(BaseModel):
    request_id: str
    text: str
    meta: RouteMeta


# ---- Protocols (each module implements one or more of these) ----
@runtime_checkable
class Guard(Protocol):                                   # M5
    async def screen(self, req: RouteRequest) -> RiskReport: ...
    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool: ...
    async def settle(
        self, tenant_id: str, request_id: str, hop: int, actual_usd: float
    ) -> None: ...
    async def check_output(self, req: RouteRequest, text: str) -> list[str]: ...


@runtime_checkable
class Analyzer(Protocol):                                # M3
    async def analyze(self, req: RouteRequest) -> AnalysisResult: ...


@runtime_checkable
class Tool(Protocol):                                    # M3
    name: str
    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult: ...


@runtime_checkable
class CapabilityStore(Protocol):                         # M4
    async def q_hat(self, model_id: str, task_class: str, bucket: str) -> tuple[float, int]: ...
    async def is_degraded(self, model_id: str, task_class: str) -> bool: ...
    async def update(
        self, model_id: str, task_class: str, bucket: str, success: bool, weight: float = 1.0
    ) -> None: ...


@runtime_checkable
class Router(Protocol):                                  # M1
    async def decide(
        self, req: RouteRequest, analysis: AnalysisResult, tenant: TenantState
    ) -> RouteDecision: ...
    async def next_candidate(
        self,
        decision: RouteDecision,
        failed: list[ProviderResult],
        reason: Literal["error", "quality"],
        remaining_ms: int | None,
        remaining_usd: float,
    ) -> str | None: ...


@runtime_checkable
class Executor(Protocol):                                # M2
    async def call(
        self, model_id: str, messages: list[Message], max_output_tokens: int, timeout_s: float
    ) -> ProviderResult: ...
    async def get_health(self, model_id: str) -> dict[str, Any]: ...


@runtime_checkable
class Evaluator(Protocol):                               # M4
    async def gate(
        self, req: RouteRequest, analysis: AnalysisResult, result: ProviderResult, q_hat: float
    ) -> GateResult: ...
