"""Intent and TaskClass classification (v0 rule-based + optional v1 learned ML).

Supports all 11 M3 intent categories without requiring an external LLM:
- question_answering
- explanation
- coding
- summarization
- translation
- reasoning
- creative_writing
- data_analysis
- calculation
- document_search
- general
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from routellm.analyzer.schemas import IntentDetail
from routellm.contracts.models import Features, TaskClass

INTENT_CATEGORIES: tuple[str, ...] = (
    "question_answering",
    "explanation",
    "coding",
    "summarization",
    "translation",
    "reasoning",
    "creative_writing",
    "data_analysis",
    "calculation",
    "document_search",
    "general",
)

INTENT_TO_TASK_CLASS: dict[str, TaskClass] = {
    "question_answering": TaskClass.QA_SIMPLE,
    "explanation": TaskClass.QA_SIMPLE,
    "coding": TaskClass.CODE,
    "summarization": TaskClass.SUMMARIZE,
    "translation": TaskClass.REWRITE,
    "reasoning": TaskClass.REASONING,
    "creative_writing": TaskClass.REWRITE,
    "data_analysis": TaskClass.EXTRACT,
    "calculation": TaskClass.MATH,
    "document_search": TaskClass.QA_SIMPLE,
    "general": TaskClass.CHAT,
}

_PURE_ARITH_RE = re.compile(
    r"^\s*(?:what\s+is|calculate|compute|evaluate|solve)?\s*"
    r"[\d\.\(\)\+\-\*/%\^\s]+(?:\?)?\s*$",
    re.IGNORECASE,
)

_INTENT_RULES: list[tuple[str, re.Pattern[str], float, str]] = [
    (
        "calculation",
        re.compile(
            r"\b(calculate|compute|evaluate|sum of|product of|percentage|percent of|"
            r"divide|multiply|subtract|add|sqrt|factorial|modulus|interest|compound)\b|"
            r"(?:\d+\s*[\+\-\*/\^%]\s*\d+)",
            re.IGNORECASE,
        ),
        0.92,
        "Arithmetic expression or explicit numerical calculation cues",
    ),
    (
        "coding",
        re.compile(
            r"(```|\b(write a (?:\w+\s+)?(?:function|script|program|class|query|regex|test)|"
            r"api endpoint|implement|refactor|debug|unit test|pytest|stack trace|compile|"
            r"fix the (?:bug|race)|code snippet|sql query|dockerfile|python function|"
            r"javascript|typescript function)\b)",
            re.IGNORECASE,
        ),
        0.90,
        "Programming task, code syntax, or software implementation request",
    ),
    (
        "document_search",
        re.compile(
            r"\b(search (?:the )?(?:docs|documents|knowledge base|kb|policy|manual|files)|"
            r"look ?up in (?:the )?(?:docs|kb|knowledge base|policy)|"
            r"according to (?:our|the) (?:docs|documentation|policy|handbook|runbook)|"
            r"find in (?:the )?(?:knowledge base|documentation|records))\b",
            re.IGNORECASE,
        ),
        0.91,
        "Explicit request to search local documents or knowledge base",
    ),
    (
        "translation",
        re.compile(
            r"\b(translate|translation|in (?:spanish|french|german|hindi|telugu|tamil|"
            r"japanese|chinese|mandarin|arabic|portuguese|italian|korean)|"
            r"to (?:spanish|french|german|hindi|telugu|tamil|japanese|chinese|english))\b",
            re.IGNORECASE,
        ),
        0.91,
        "Explicit language translation request",
    ),
    (
        "summarization",
        re.compile(
            r"\b(summarize|summarise|summary|tl;dr|tldr|condense|key takeaways|"
            r"recap|bullet points of|executive summary|brief overview of)\b",
            re.IGNORECASE,
        ),
        0.90,
        "Summarization or condensation request",
    ),
    (
        "data_analysis",
        re.compile(
            r"\b(analyze (?:this )?(?:data|csv|dataset|table|logs|metrics|json)|"
            r"extract (?:fields|entities|json|table|columns)|parse (?:csv|json|logs)|"
            r"correlation|regression|outliers|kpi|aggregate|trend|anomalies|statistics)\b",
            re.IGNORECASE,
        ),
        0.87,
        "Data extraction, tabular parsing, or analytical metrics cues",
    ),
    (
        "creative_writing",
        re.compile(
            r"\b(write a (?:story|poem|haiku|essay|novel|script|song|tagline|slogan|"
            r"blog post|cover letter|email)|compose a|brainstorm ideas|creative|fiction|"
            r"dialogue between|metaphor)\b",
            re.IGNORECASE,
        ),
        0.86,
        "Creative composition or storytelling cues",
    ),
    (
        "reasoning",
        re.compile(
            r"\b(prove|proof|derive|why does|compare and contrast|trade-?offs?|"
            r"pros and cons|design a (?:system|architecture|distributed)|architect|"
            r"evaluate|logical|deduce|paradox|strategy|root cause)\b",
            re.IGNORECASE,
        ),
        0.85,
        "Multi-step reasoning, design, or comparative evaluation cues",
    ),
    (
        "explanation",
        re.compile(
            r"\b(explain|how does|how do|what does .+ mean|walk me through|"
            r"describe how|teach me|conceptual|intuition behind|with an example)\b",
            re.IGNORECASE,
        ),
        0.84,
        "Conceptual explanation or walkthrough request",
    ),
    (
        "question_answering",
        re.compile(
            r"^(\s*(?:what|who|when|where|which|is|are|can|does|do|define|name)\b)|(\?$)",
            re.IGNORECASE,
        ),
        0.78,
        "Direct factual or informational question",
    ),
]

_DESIGN_RE = re.compile(
    r"\b(design a|architect|system design|scalable|microservices|banking system|roadmap)\b",
    re.IGNORECASE,
)


class IntentClassifier:
    """Classifies prompt intent (11 categories) and contracts TaskClass."""

    def __init__(
        self,
        model_path: Path | None = None,
        mode: Literal["auto", "fast", "learned"] = "auto",
    ) -> None:
        self._mode = mode
        self._learned_artifact: dict[str, Any] | None = None
        if mode != "fast" and model_path is not None and model_path.exists():
            self._load_artifact(model_path)

    def _load_artifact(self, path: Path) -> None:
        try:
            import joblib  # type: ignore[import-untyped]

            loaded = joblib.load(path)
            if isinstance(loaded, dict) and "pipeline" in loaded:
                self._learned_artifact = loaded
        except Exception:
            self._learned_artifact = None

    @property
    def has_learned_model(self) -> bool:
        return self._learned_artifact is not None

    def classify(self, text: str, features: Features) -> IntentDetail:
        """Classify intent and map to frozen TaskClass without calling any external LLM."""
        v0 = self._classify_v0(text, features)
        if self._mode == "fast" or self._learned_artifact is None:
            return v0

        # Pure arithmetic and strong explicit rule matches keep deterministic precision
        if _PURE_ARITH_RE.match(text):
            return v0

        try:
            pipeline = self._learned_artifact["pipeline"]
            probs = pipeline.predict_proba([text])[0]
            classes = list(pipeline.classes_)
            best_idx = max(range(len(probs)), key=lambda i: float(probs[i]))
            ml_intent = str(classes[best_idx])
            ml_conf = float(probs[best_idx])

            if v0.classifier_mode == "v0_rule" and v0.intent != "general" and v0.confidence >= 0.88:
                # High-confidence explicit rule wins when v0 matched strongly
                return v0

            if ml_intent in INTENT_TO_TASK_CLASS and ml_conf >= 0.45:
                task_cls = self._resolve_task_class(ml_intent, text)
                return IntentDetail(
                    intent=ml_intent,
                    task_class=task_cls.value,
                    confidence=round(min(0.96, ml_conf), 3),
                    calibrated=False,
                    reason=f"Learned intent classifier ({ml_intent})",
                    classifier_mode="v1_learned",
                )
        except Exception:
            pass
        return v0

    def _resolve_task_class(self, intent: str, text: str) -> TaskClass:
        if intent == "reasoning" and _DESIGN_RE.search(text):
            return TaskClass.PLANNING_DESIGN
        return INTENT_TO_TASK_CLASS.get(intent, TaskClass.OTHER)

    def _classify_v0(self, text: str, features: Features) -> IntentDetail:
        if not text.strip():
            return IntentDetail(
                intent="general",
                task_class=TaskClass.CHAT.value,
                confidence=0.5,
                calibrated=False,
                reason="Empty or whitespace-only prompt",
                classifier_mode="v0_rule",
            )

        if _PURE_ARITH_RE.match(text):
            return IntentDetail(
                intent="calculation",
                task_class=TaskClass.MATH.value,
                confidence=0.97,
                calibrated=False,
                reason="Pure arithmetic expression detected",
                classifier_mode="v0_rule",
            )

        scores: list[tuple[str, float, str, int]] = []
        for intent, pattern, base_conf, explanation in _INTENT_RULES:
            matches = pattern.findall(text)
            if matches:
                hit_boost = min(0.06, 0.02 * (len(matches) - 1))
                scores.append((intent, min(0.96, base_conf + hit_boost), explanation, len(matches)))

        if features.has_code and not any(s[0] == "coding" for s in scores):
            scores.append(("coding", 0.86, "Code syntax detected in features", 1))

        if scores:
            # Prefer specific domain intents over generic question_answering when both match
            scores.sort(
                key=lambda item: (
                    item[0] != "question_answering",
                    item[1],
                    item[3],
                ),
                reverse=True,
            )
            best_intent, best_conf, best_reason, _ = scores[0]
            task_cls = self._resolve_task_class(best_intent, text)
            return IntentDetail(
                intent=best_intent,
                task_class=task_cls.value,
                confidence=round(best_conf, 3),
                calibrated=False,
                reason=best_reason,
                classifier_mode="v0_rule",
            )

        return IntentDetail(
            intent="general",
            task_class=TaskClass.CHAT.value,
            confidence=0.62,
            calibrated=False,
            reason="General conversational or open-ended prompt",
            classifier_mode="v0_rule",
        )
