"""Tool requirement detection respecting config/tools.yaml and privacy rules."""

from __future__ import annotations

import re

from routellm.analyzer.config import M3Settings
from routellm.analyzer.schemas import ToolDetectionDetail
from routellm.contracts.models import PrivacyClass

_PURE_EXPR_RE = re.compile(
    r"^\s*(?:(?:what\s+is|calculate|compute|evaluate|solve)\s+)?"
    r"[\d\.\(\)\+\-\*/%\^\s]+(?:\?)?\s*$",
    re.IGNORECASE,
)
_INLINE_ARITH_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:[\+\-\*/%\^]|\*\*)\s*\d+(?:\.\d+)?\b"
)
_CALC_KEYWORDS_RE = re.compile(
    r"\b(calculate|compute|evaluate|sqrt|factorial|percent|percentage)\b",
    re.IGNORECASE,
)
_KB_KEYWORDS_RE = re.compile(
    r"\b(knowledge base|kb|documentation|our docs|policy|handbook|runbook|"
    r"local docs|internal docs|according to the docs)\b",
    re.IGNORECASE,
)
_WEB_KEYWORDS_RE = re.compile(
    r"\b(search the web|web search|latest news|online lookup|google for)\b",
    re.IGNORECASE,
)
_IMAGE_GEN_RE = re.compile(
    r"(?:\b(?:create|generate|make|draw|paint|sketch|render|produce|design|show me)\s+"
    r"(?:me\s+)?(?:a|an|the)?\s*"
    r"(?:[\w-]+\s+){0,3}"
    r"(?:image|picture|photo|photograph|illustration|artwork|painting|drawing|"
    r"portrait|wallpaper|logo|icon|avatar|banner|poster|graphic)\b)"
    r"|(?:\b(?:draw|paint|sketch)\s+(?:me\s+)?(?:a|an)\s+(?!diagram|chart|graph|table|flowchart)\w+)",
    re.IGNORECASE,
)


class ToolDetector:
    """Determines which safe M3 tools a request requires."""

    def __init__(self, settings: M3Settings | None = None) -> None:
        self._settings = settings or M3Settings()

    def detect(
        self,
        text: str,
        intent: str,
        privacy: PrivacyClass,
        allow_tools: bool = True,
    ) -> ToolDetectionDetail:
        if not allow_tools or not text.strip():
            return ToolDetectionDetail(needs_tools=[], pure_arithmetic=False, reasons={})

        needs: list[str] = []
        reasons: dict[str, str] = {}
        pure_arith = False

        if self._settings.calculator_enabled:
            is_pure = bool(_PURE_EXPR_RE.match(text))
            has_inline = bool(_INLINE_ARITH_RE.search(text))
            has_calc_intent = intent == "calculation" and (
                is_pure or has_inline or bool(_CALC_KEYWORDS_RE.search(text))
            )
            if is_pure or has_inline or has_calc_intent:
                needs.append("calculator")
                pure_arith = is_pure
                reasons["calculator"] = (
                    "Pure arithmetic expression (eligible to skip LLM)"
                    if is_pure
                    else "Arithmetic calculation detected in prompt"
                )

        if self._settings.kb_enabled:
            if intent == "document_search" or _KB_KEYWORDS_RE.search(text):
                needs.append("kb_retrieval")
                reasons["kb_retrieval"] = "Knowledge-base / local document search requested"

        if self._settings.web_search_enabled:
            if _WEB_KEYWORDS_RE.search(text):
                if (
                    not self._settings.web_search_require_public_privacy
                    or privacy == PrivacyClass.PUBLIC
                ):
                    needs.append("web_search")
                    reasons["web_search"] = "Web search requested on PUBLIC prompt"

        if self._settings.image_generation_enabled:
            if _IMAGE_GEN_RE.search(text):
                if (
                    not self._settings.image_generation_require_public_privacy
                    or privacy == PrivacyClass.PUBLIC
                ):
                    needs.append("image_generation")
                    reasons["image_generation"] = (
                        "Image generation requested (@cf/black-forest-labs/flux-1-schnell)"
                    )

        return ToolDetectionDetail(
            needs_tools=needs,
            pure_arithmetic=pure_arith,
            reasons=reasons,
        )
