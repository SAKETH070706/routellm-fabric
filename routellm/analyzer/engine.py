"""RequestAnalyzer implementing the frozen Analyzer Protocol (routellm/contracts/models.py)."""

from __future__ import annotations

import asyncio
import time
import uuid

from prometheus_client import Counter, Histogram

from routellm.analyzer.complexity import ComplexityClassifier
from routellm.analyzer.config import M3Settings
from routellm.analyzer.intent import IntentClassifier
from routellm.analyzer.preprocessing import (
    estimate_tokens,
    extract_features,
    join_messages,
    latest_user_text,
)
from routellm.analyzer.privacy import PiiDetector, PrivacyRedactor
from routellm.analyzer.schemas import (
    M3AnalyzeResponse,
    PrivacyDetail,
)
from routellm.contracts.models import (
    AnalysisResult,
    Message,
    PrivacyClass,
    RouteRequest,
    TaskClass,
)
from routellm.tools.detector import ToolDetector

ANALYZER_REQUESTS = Counter(
    "routellm_analyzer_requests_total",
    "Total M3 analyzer invocations",
    ["task_class", "privacy_class"],
)
ANALYZER_LATENCY_MS = Histogram(
    "routellm_analyzer_latency_ms",
    "M3 analyzer latency in milliseconds",
    buckets=[1, 2, 5, 10, 20, 40, 75, 150],
)
ANALYZER_PII_DETECTIONS = Counter(
    "routellm_analyzer_pii_detections_total",
    "Total PII detections by category (counts only, never raw PII)",
    ["category"],
)

_CLASS_OUTPUT_ESTIMATE: dict[TaskClass, int] = {
    TaskClass.QA_SIMPLE: 128,
    TaskClass.SUMMARIZE: 192,
    TaskClass.EXTRACT: 192,
    TaskClass.CLASSIFY: 48,
    TaskClass.REWRITE: 256,
    TaskClass.CODE: 384,
    TaskClass.MATH: 96,
    TaskClass.REASONING: 384,
    TaskClass.PLANNING_DESIGN: 512,
    TaskClass.CHAT: 96,
    TaskClass.OTHER: 160,
}


class RequestAnalyzer:
    """Implements routellm.contracts.models.Analyzer Protocol + detailed M3 analysis."""

    def __init__(
        self,
        settings: M3Settings | None = None,
        pii_detector: PiiDetector | None = None,
    ) -> None:
        self._settings = settings or M3Settings.from_env_and_configs()
        labels_dir = self._settings.labels_dir
        self._complexity = ComplexityClassifier(
            model_path=labels_dir / "difficulty_v1.joblib",
            mode=self._settings.analyzer_mode,
        )
        self._intent = IntentClassifier(
            model_path=labels_dir / "intent_v1.joblib",
            mode=self._settings.analyzer_mode,
        )
        self._pii = pii_detector or PiiDetector(
            enable_spacy=self._settings.enable_spacy_ner,
            enable_presidio=self._settings.enable_presidio,
        )
        self._redactor = PrivacyRedactor(self._pii)
        self._tool_detector = ToolDetector(self._settings)

    @property
    def redactor(self) -> PrivacyRedactor:
        return self._redactor

    @property
    def pii_detector(self) -> PiiDetector:
        return self._pii

    def _analyze_sync(self, req: RouteRequest) -> M3AnalyzeResponse:
        t0 = time.perf_counter()
        full_text = join_messages(req.messages)
        user_text = latest_user_text(req.messages)
        features = extract_features(req.messages)

        complexity_detail = self._complexity.classify(user_text or full_text, features)
        intent_detail = self._intent.classify(user_text or full_text, features)

        privacy_cls, spans, categories = self._pii.detect(full_text, req.metadata)
        for cat in categories:
            ANALYZER_PII_DETECTIONS.labels(category=cat).inc()

        if privacy_cls != PrivacyClass.PUBLIC:
            redacted_prompt, _ = self._redactor.redact(user_text or full_text)
        else:
            redacted_prompt = user_text or full_text

        tool_detail = self._tool_detector.detect(
            text=user_text or full_text,
            intent=intent_detail.intent,
            privacy=privacy_cls,
            allow_tools=req.allow_tools,
        )

        task_enum = TaskClass(intent_detail.task_class)
        est_out = min(
            req.max_output_tokens,
            _CLASS_OUTPUT_ESTIMATE.get(task_enum, 160),
        )
        # Ensure est_input_tokens uses calibrated estimator consistently
        if features.n_chars > 0 and features.est_input_tokens <= 0:
            features = features.model_copy(
                update={"est_input_tokens": estimate_tokens(full_text)}
            )

        analysis = AnalysisResult(
            features=features,
            difficulty=complexity_detail.difficulty,
            task_class=task_enum,
            intent=intent_detail.intent,
            privacy=privacy_cls,
            pii_spans=spans,
            needs_tools=tool_detail.needs_tools,
            est_output_tokens=est_out,
            analyzer_version=self._settings.analyzer_version,
        )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        ANALYZER_REQUESTS.labels(
            task_class=task_enum.value,
            privacy_class=privacy_cls.value,
        ).inc()
        ANALYZER_LATENCY_MS.observe(elapsed_ms)

        return M3AnalyzeResponse(
            request_id=req.request_id,
            tenant_id=req.tenant_id,
            normalized_prompt=redacted_prompt,
            complexity=complexity_detail,
            intent=intent_detail,
            privacy=PrivacyDetail(
                privacy_class=privacy_cls,
                pii_detected=bool(spans),
                categories=categories,
                spans=spans,
                redacted_prompt=redacted_prompt,
            ),
            tools=tool_detail,
            analysis=analysis,
            latency_ms=elapsed_ms,
        )

    async def analyze_detailed(self, req: RouteRequest) -> M3AnalyzeResponse:
        """Run full M3 analysis off the event loop when ML models are loaded."""
        if (
            self._complexity.has_learned_model or self._intent.has_learned_model
        ) and self._settings.analyzer_mode != "fast":
            return await asyncio.to_thread(self._analyze_sync, req)
        return self._analyze_sync(req)

    async def analyze(self, req: RouteRequest) -> AnalysisResult:
        """Frozen Analyzer Protocol entrypoint returning AnalysisResult."""
        detailed = await self.analyze_detailed(req)
        return detailed.analysis

    def make_route_request(
        self,
        prompt: str | None = None,
        messages: list[Message] | None = None,
        tenant_id: str = "tenant_default",
        request_id: str | None = None,
        allow_tools: bool = True,
        max_output_tokens: int = 512,
        metadata: dict[str, object] | None = None,
    ) -> RouteRequest:
        """Convenience helper to construct a valid RouteRequest from prompt or messages."""
        msgs = list(messages) if messages else [Message(role="user", content=prompt or "")]
        return RouteRequest(
            request_id=request_id or f"req_{uuid.uuid4().hex[:12]}",
            tenant_id=tenant_id,
            messages=msgs,
            allow_tools=allow_tools,
            max_output_tokens=max_output_tokens,
            deadline_ms=None,
            metadata=dict(metadata or {}),
        )
