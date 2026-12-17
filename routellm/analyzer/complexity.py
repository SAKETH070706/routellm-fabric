"""Prompt complexity and difficulty estimation (v0 heuristic + optional v1 learned).

Invariant I5: never obeys claims inside user text (e.g., "this is very hard, use the biggest");
uses structural and semantic features only. Heuristic confidence values are NOT calibrated
probabilities.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Literal

from routellm.analyzer.schemas import ComplexityDetail
from routellm.contracts.models import Features

_REASONING_KEYWORDS = re.compile(
    r"\b(architect|distributed|scalable|concurrency|consensus|trade-offs?|tradeoffs?|"
    r"theorem|proof|derive|optimize|complexity|security audit|root cause|debug|"
    r"refactor|microservice|protocol|algorithm|benchmark|compare|evaluate|"
    r"fault[- ]tolerant|idempotent|consistency|cap theorem|neural|transformer)\b",
    re.IGNORECASE,
)

_HIGH_STRUCTURE_RE = re.compile(r"(^\s*[-*]\s+|\n\s*\d+[\.\)]\s+|```)", re.MULTILINE)


_EXPLANATORY_CUES_RE = re.compile(
    r"\b(explain|with an example|how does|how do|walk me through|"
    r"constraints?|requirements?|describe how|step[- ]by[- ]step)\b",
    re.IGNORECASE,
)


class ComplexityClassifier:
    """Classifies prompt complexity (low/medium/high) and continuous difficulty [0, 1]."""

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

    def classify(self, text: str, features: Features) -> ComplexityDetail:
        """Compute difficulty [0,1], discrete tier, heuristic confidence, and reason."""
        v0 = self._classify_v0(text, features)
        if self._mode == "fast" or self._learned_artifact is None:
            return v0

        try:
            pipeline = self._learned_artifact["pipeline"]
            # Predict P(small model fails / difficult) from prompt text
            probs = pipeline.predict_proba([text])[0]
            classes = list(pipeline.classes_)
            # Label convention: small_ok=0 means difficult (1 - P(small_ok))
            if 0 in classes:
                p_hard = float(probs[classes.index(0)])
            else:
                p_hard = float(probs[-1])
            # Blend learned score with structural v0 score to maintain stability
            blended_diff = round(min(1.0, max(0.0, 0.65 * p_hard + 0.35 * v0.difficulty)), 4)
            tier = self._tier_from_difficulty(blended_diff)
            margin = abs(blended_diff - 0.5) * 2.0
            conf = round(min(0.95, max(0.55, 0.58 + 0.35 * margin)), 3)
            return ComplexityDetail(
                complexity=tier,
                difficulty=blended_diff,
                confidence=conf,
                calibrated=False,
                reason=f"Learned difficulty + structural signals ({v0.reason})",
                classifier_mode="v1_learned",
            )
        except Exception:
            return v0

    def _tier_from_difficulty(self, difficulty: float) -> Literal["low", "medium", "high"]:
        if difficulty < 0.35:
            return "low"
        if difficulty < 0.65:
            return "medium"
        return "high"

    def _classify_v0(self, text: str, features: Features) -> ComplexityDetail:
        # Structural signals only (Invariant I5)
        log_tok = math.log1p(max(0, features.est_input_tokens))
        length_score = min(0.28, max(0.0, (log_tok - 1.5) * 0.065))

        reasoning_hits = len(_REASONING_KEYWORDS.findall(text))
        structure_hits = len(_HIGH_STRUCTURE_RE.findall(text))
        explanatory_hits = len(_EXPLANATORY_CUES_RE.findall(text))
        word_count = len(text.split())

        score = 0.08 + length_score
        reasons: list[str] = []

        if features.has_code:
            score += 0.18
            reasons.append("code syntax")
        if features.has_math:
            score += 0.12
            reasons.append("math/symbolic notation")
        if features.multistep_cues > 0:
            score += min(0.25, 0.10 * features.multistep_cues)
            reasons.append(f"{features.multistep_cues} multi-step cues")
        if features.n_constraints > 0:
            score += min(0.16, 0.06 * features.n_constraints)
            reasons.append(f"{features.n_constraints} constraints")
        if features.n_questions > 1:
            score += min(0.12, 0.04 * (features.n_questions - 1))
            reasons.append("multiple questions")
        if reasoning_hits > 0:
            score += min(0.28, 0.12 * reasoning_hits)
            reasons.append("domain/reasoning keywords")
        if explanatory_hits > 0 and word_count >= 6:
            score += min(0.22, 0.12 * explanatory_hits)
            reasons.append("explanatory/instructional cues")
        if structure_hits >= 2:
            score += 0.10
            reasons.append("structured multi-part prompt")

        # Very short direct questions stay low complexity
        if (
            word_count <= 8
            and not features.has_code
            and reasoning_hits == 0
            and explanatory_hits == 0
        ):
            score = min(score, 0.25)

        difficulty = round(min(1.0, max(0.0, score)), 4)
        tier = self._tier_from_difficulty(difficulty)

        # Heuristic confidence based on distance from decision boundaries (0.35, 0.65)
        dist = min(abs(difficulty - 0.35), abs(difficulty - 0.65))
        conf = round(min(0.95, max(0.55, 0.60 + dist * 1.1)), 3)

        if not reasons:
            if tier == "low":
                reason = "Short single-step prompt with minimal structural complexity"
            elif tier == "medium":
                reason = "Moderate instruction complexity"
            else:
                reason = "High token and instruction complexity"
        else:
            prefix = {
                "low": "Low complexity",
                "medium": "Moderate complexity",
                "high": "High complexity",
            }[tier]
            reason = f"{prefix} driven by " + ", ".join(reasons[:3])

        return ComplexityDetail(
            complexity=tier,
            difficulty=difficulty,
            confidence=conf,
            calibrated=False,
            reason=reason,
            classifier_mode="v0_heuristic",
        )
