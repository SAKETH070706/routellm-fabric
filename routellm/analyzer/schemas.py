"""Pydantic v2 request and response schemas for M3 endpoints and pipeline."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from routellm.contracts.models import (
    AnalysisResult,
    Message,
    PiiSpan,
    PolicyProfile,
    PrivacyClass,
)


class ComplexityDetail(BaseModel):
    """Complexity classification output (heuristic confidence is not calibrated probability)."""

    complexity: Literal["low", "medium", "high"]
    difficulty: float = Field(ge=0.0, le=1.0)
    confidence: float = Field(ge=0.0, le=1.0)
    calibrated: bool = False
    reason: str
    classifier_mode: str = "v0_heuristic"


class IntentDetail(BaseModel):
    """Intent classification output across all 11 M3 intent categories."""

    intent: str
    task_class: str
    confidence: float = Field(ge=0.0, le=1.0)
    calibrated: bool = False
    reason: str
    classifier_mode: str = "v0_rule"


class PrivacyDetail(BaseModel):
    """Privacy assessment with offsets only (never raw PII)."""

    privacy_class: PrivacyClass
    pii_detected: bool
    categories: list[str] = Field(default_factory=list)
    spans: list[PiiSpan] = Field(default_factory=list)
    redacted_prompt: str


class ToolDetectionDetail(BaseModel):
    """Detected tool requirements for a prompt."""

    needs_tools: list[str] = Field(default_factory=list)
    pure_arithmetic: bool = False
    reasons: dict[str, str] = Field(default_factory=dict)


class M3AnalyzeRequest(BaseModel):
    """Request payload for POST /api/v1/m3/analyze and POST /api/v1/m3/process."""

    request_id: str | None = None
    tenant_id: str = "tenant_default"
    prompt: str | None = None
    messages: list[Message] | None = None
    profile: PolicyProfile = PolicyProfile.BALANCED
    max_output_tokens: int = Field(512, ge=1, le=4096)
    allow_tools: bool = True
    use_cache: bool = True
    system_context: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class M3AnalyzeResponse(BaseModel):
    """Structured prompt intelligence metadata returned by ANALYSIS MODE."""

    request_id: str
    tenant_id: str
    normalized_prompt: str
    complexity: ComplexityDetail
    intent: IntentDetail
    privacy: PrivacyDetail
    tools: ToolDetectionDetail
    analysis: AnalysisResult
    latency_ms: float


class M3ToolExecutionSummary(BaseModel):
    """Summary of a tool executed during FULL PROCESS MODE."""

    tool: str
    ok: bool
    output: str
    untrusted: bool = True
    sources: list[str] = Field(default_factory=list)


class M3CacheMetadata(BaseModel):
    """Cache lookup and storage metadata."""

    cache_hit: bool = False
    cache_layer: Literal["none", "exact", "semantic"] = "none"
    similarity: float | None = None
    stored: bool = False
    skip_reason: str | None = None


class M3ProcessResponse(BaseModel):
    """Full prompt processing response returned by FULL PROCESS MODE."""

    request_id: str
    tenant_id: str
    response_text: str
    provider_used: str
    model_used: str
    is_mock_response: bool = False
    analysis: M3AnalyzeResponse
    cache: M3CacheMetadata
    tools_executed: list[M3ToolExecutionSummary] = Field(default_factory=list)
    latency_ms: float


class M3CacheSearchRequest(BaseModel):
    """Request payload for POST /api/v1/m3/cache/search."""

    tenant_id: str = "tenant_default"
    prompt: str
    threshold: float | None = Field(None, ge=0.0, le=1.0)
    context_hash: str | None = None
    top_k: int = Field(5, ge=1, le=20)


class M3CacheSearchMatch(BaseModel):
    """A single semantic/exact cache match returned by /api/v1/m3/cache/search."""

    cache_layer: Literal["exact", "semantic"]
    key: str
    similarity: float
    prompt_preview: str
    response_preview: str
    intent: str | None = None
    created_at: float


class M3CacheSearchResponse(BaseModel):
    """Response payload for POST /api/v1/m3/cache/search."""

    tenant_id: str
    blocked_for_privacy: bool = False
    matches: list[M3CacheSearchMatch] = Field(default_factory=list)


class M3ClearCacheResponse(BaseModel):
    """Response payload for DELETE /api/v1/m3/cache."""

    ok: bool
    tenant_id: str | None = None
    cleared_exact: int
    cleared_semantic: int


class M3HealthResponse(BaseModel):
    """Health check response for GET /api/v1/m3/health."""

    status: str
    analyzer_version: str
    redis_connected: bool
    cache_backend: str
    embedding_backend: str
    spacy_available: bool
    presidio_available: bool
    sklearn_available: bool
    kb_document_count: int
