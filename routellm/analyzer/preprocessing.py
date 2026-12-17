"""Prompt preprocessing, token estimation, and deterministic feature extraction."""

from __future__ import annotations

import importlib
import re
import unicodedata
import zlib
from typing import Any

from routellm.contracts.models import Features, Message

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

_CODE_PATTERNS = re.compile(
    r"(```|def\s+\w+\s*\(|class\s+\w+|import\s+\w+|from\s+\w+\s+import|"
    r"function\s+\w+\s*\(|const\s+\w+\s*=|let\s+\w+\s*=|SELECT\s+.+\s+FROM|"
    r"<\?php|#include\s+<|public\s+static\s+void|fn\s+\w+\s*\(|=>)",
    re.IGNORECASE,
)
_MATH_PATTERNS = re.compile(
    r"(\d+\s*[\+\-\*/\^%]\s*\d+|\\frac|\\sum|\\int|\bcalculate\b|\bsolve\b|"
    r"\bequation\b|\bsqrt\b|\bderivative\b|\bintegral\b|[=<>]\s*\d+)",
    re.IGNORECASE,
)
_CONSTRAINT_PATTERNS = re.compile(
    r"\b(must|only|exactly|at least|at most|no more than|under \d+|within \d+|"
    r"bullet|json|markdown|table|concise|brief|step-by-step|without using)\b",
    re.IGNORECASE,
)
_MULTISTEP_PATTERNS = re.compile(
    r"\b(first|then|next|finally|step by step|compare|contrast|trade-offs?|tradeoffs?|"
    r"design|architect|plan|analyze|evaluate|pros and cons|multiple|workflow)\b",
    re.IGNORECASE,
)

_tiktoken_enc: Any = None
_tiktoken_checked = False


def _get_tiktoken_encoder() -> Any:
    global _tiktoken_enc, _tiktoken_checked
    if not _tiktoken_checked:
        _tiktoken_checked = True
        try:
            tiktoken = importlib.import_module("tiktoken")
            _tiktoken_enc = tiktoken.get_encoding("cl100k_base")
        except Exception:
            _tiktoken_enc = None
    return _tiktoken_enc


def normalize_text(text: str) -> str:
    """Apply NFKC normalization, strip zero-width chars, and collapse redundant spacing."""
    if not text:
        return ""
    cleaned = unicodedata.normalize("NFKC", text)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", cleaned)
    return cleaned.strip()


def join_messages(messages: list[Message]) -> str:
    """Join message contents deterministically for analysis."""
    return "\n".join(normalize_text(m.content) for m in messages if m.content.strip())


def latest_user_text(messages: list[Message]) -> str:
    """Extract the most recent user message content, normalized."""
    for m in reversed(messages):
        if m.role == "user" and m.content.strip():
            return normalize_text(m.content)
    return join_messages(messages)


def estimate_tokens(text: str) -> int:
    """Estimate token count using tiktoken when available, else calibrated chars/3.8."""
    if not text:
        return 0
    enc = _get_tiktoken_encoder()
    if enc is not None:
        try:
            return max(1, len(enc.encode(text)))
        except Exception:
            pass
    # Calibrated English + code heuristic (~3.8 chars per token)
    return max(1, int(round(len(text) / 3.8)))


def detect_language_hint(text: str) -> str:
    """Lightweight deterministic script-based language hint (zero external deps)."""
    if not text:
        return "en"
    devanagari = sum(1 for ch in text if "\u0900" <= ch <= "\u097f")
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    cyrillic = sum(1 for ch in text if "\u0400" <= ch <= "\u04ff")
    arabic = sum(1 for ch in text if "\u0600" <= ch <= "\u06ff")
    total = max(1, len(text))
    if devanagari / total > 0.15:
        return "hi"
    if cjk / total > 0.15:
        return "zh"
    if cyrillic / total > 0.15:
        return "ru"
    if arabic / total > 0.15:
        return "ar"
    return "en"


def compute_compress_ratio(text: str) -> float:
    """Compute zlib compressed / raw byte ratio (very low indicates repetitive text)."""
    raw = text.encode("utf-8", errors="ignore")
    if not raw:
        return 1.0
    compressed = zlib.compress(raw, level=6)
    return round(min(2.0, len(compressed) / len(raw)), 4)


def extract_features(messages: list[Message] | str) -> Features:
    """Extract pure deterministic Features from messages or raw prompt text (<10 ms)."""
    if isinstance(messages, str):
        joined = normalize_text(messages)
    else:
        joined = join_messages(messages)

    n_chars = len(joined)
    est_tokens = max(1, estimate_tokens(joined)) if n_chars > 0 else 0
    has_code = bool(_CODE_PATTERNS.search(joined))
    has_math = bool(_MATH_PATTERNS.search(joined))
    n_constraints = len(_CONSTRAINT_PATTERNS.findall(joined))
    n_questions = joined.count("?")
    multistep_cues = len(_MULTISTEP_PATTERNS.findall(joined))
    language = detect_language_hint(joined)
    compress_ratio = compute_compress_ratio(joined)

    return Features(
        n_chars=n_chars,
        est_input_tokens=est_tokens,
        has_code=has_code,
        has_math=has_math,
        n_constraints=n_constraints,
        n_questions=n_questions,
        multistep_cues=multistep_cues,
        language=language,
        compress_ratio=compress_ratio,
    )
