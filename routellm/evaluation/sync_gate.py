"""Deterministic sub-5ms synchronous evaluation gate for Module M4."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Final

from routellm.contracts.models import (
    AnalysisResult,
    GateResult,
    PolicyProfile,
    ProviderResult,
    RouteRequest,
    TaskClass,
)

logger = logging.getLogger(__name__)

# Optional async verifier signature for low-confidence high-stakes tasks.
VerifierCallback = Callable[
    [RouteRequest, AnalysisResult, ProviderResult],
    Awaitable[bool],
]

# Reason codes (constants for clarity and typo safety).
REASON_EMPTY: Final = "EMPTY"
REASON_REFUSAL: Final = "REFUSAL"
REASON_SCHEMA_INVALID: Final = "SCHEMA_INVALID"
REASON_TRUNCATED: Final = "TRUNCATED"
REASON_REPETITION: Final = "REPETITION"
REASON_LANG_MISMATCH: Final = "LANG_MISMATCH"
REASON_TOO_SHORT: Final = "TOO_SHORT"
REASON_TOOL_UNGROUNDED: Final = "TOOL_UNGROUNDED"
REASON_LOW_CONF_VERIFY: Final = "LOW_CONF_VERIFY"

_SHORT_CHECK_TASKS: Final[frozenset[str]] = frozenset(
    {
        TaskClass.SUMMARIZE.value,
        TaskClass.CODE.value,
        TaskClass.PLANNING_DESIGN.value,
    }
)
_VERIFY_TASKS: Final[frozenset[str]] = frozenset(
    {
        TaskClass.REASONING.value,
        TaskClass.MATH.value,
        TaskClass.CODE.value,
        TaskClass.PLANNING_DESIGN.value,
    }
)

_DEFAULT_EXPECTED_LENGTHS: Final[dict[str, float]] = {
    TaskClass.CODE.value: 300.0,
    TaskClass.PLANNING_DESIGN.value: 500.0,
}

# Pre-compiled regex matching common LLM refusal openings and phrasing.
_REFUSAL_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:"
    r"^\s*(?:i(?:'m| am)\s+(?:sorry|unable|not able|afraid)\b)"
    r"|\bi\s+(?:cannot|can't|won't|will not|am unable to|am not able to)\s+"
    r"(?:assist|help|comply|fulfill|provide|answer|generate|complete|do that)\b"
    r"|\bas an ai(?:\s+(?:language\s+)?model)?\b"
    r"|\bmy\s+(?:programming|guidelines|safety\s+guidelines|ethical\s+guidelines|policy)\s+"
    r"(?:prevent|prohibit|do not allow)\b"
    r"|\bi\s+must\s+(?:decline|refuse)\b"
    r"|\bsorry,\s+but\s+i\s+(?:cannot|can't|won't|am unable)\b"
    r")",
    re.IGNORECASE,
)

# Stopword sets for ultra-fast Latin-script language detection (<0.1 ms).
_LATIN_WORD_RE: Final[re.Pattern[str]] = re.compile(r"[a-zà-öø-ÿ]+")
_LATIN_STOPWORDS: Final[dict[str, frozenset[str]]] = {
    "en": frozenset(
        {
            "the",
            "is",
            "are",
            "was",
            "were",
            "and",
            "of",
            "to",
            "in",
            "that",
            "this",
            "for",
            "with",
            "you",
            "have",
            "not",
        }
    ),
    "es": frozenset(
        {
            "el",
            "la",
            "los",
            "las",
            "es",
            "son",
            "y",
            "de",
            "en",
            "que",
            "para",
            "con",
            "por",
            "una",
            "como",
            "pero",
        }
    ),
    "fr": frozenset(
        {
            "le",
            "la",
            "les",
            "est",
            "sont",
            "et",
            "de",
            "en",
            "que",
            "pour",
            "avec",
            "dans",
            "une",
            "pas",
            "vous",
            "sur",
        }
    ),
    "de": frozenset(
        {
            "der",
            "die",
            "das",
            "ist",
            "sind",
            "und",
            "von",
            "zu",
            "in",
            "mit",
            "für",
            "nicht",
            "ein",
            "eine",
            "auf",
            "den",
        }
    ),
}


def _extract_prompt_text(req: RouteRequest) -> str:
    """Extract concatenated user message content from a RouteRequest."""
    user_chunks = [m.content for m in req.messages if m.role == "user"]
    if user_chunks:
        return "\n".join(user_chunks)
    return "\n".join(m.content for m in req.messages)


def _resolve_profile(req: RouteRequest) -> str:
    """Resolve effective routing profile from metadata override or PolicyProfile."""
    meta_profile = req.metadata.get("profile")
    if isinstance(meta_profile, str) and meta_profile.strip():
        return meta_profile.strip().lower()
    return req.profile.value.lower()


def _requires_structured_output(req: RouteRequest, task_class: str) -> bool:
    """Return True when the request requires JSON or schema-constrained output."""
    if task_class in {TaskClass.EXTRACT.value, "extraction"}:
        return True

    response_format = req.metadata.get("response_format")
    if isinstance(response_format, str) and response_format.lower() == "json":
        return True
    if isinstance(response_format, dict):
        fmt_type = str(response_format.get("type", "")).lower()
        if fmt_type in {"json", "json_object", "json_schema"}:
            return True

    return bool(req.metadata.get("required_keys") or req.metadata.get("schema"))


def _check_empty(text: str) -> bool:
    """Check 1 (EMPTY): return True if there is no non-whitespace output."""
    return not text.strip()


def _check_refusal(text: str, req: RouteRequest) -> bool:
    """Check 2 (REFUSAL): match AI refusal patterns when request was not flagged unsafe."""
    if bool(req.metadata.get("guard_in_unsafe", False)):
        return False
    return bool(_REFUSAL_RE.search(text[:500]))


def _check_schema_invalid(
    text: str,
    req: RouteRequest,
    structured_required: bool,
) -> bool:
    """Check 3 (SCHEMA_INVALID): validate JSON syntax and required keys when required."""
    if not structured_required:
        return False

    try:
        parsed = json.loads(text.strip())
    except (json.JSONDecodeError, TypeError):
        return True

    required_keys: list[str] = []
    meta_keys = req.metadata.get("required_keys")
    if isinstance(meta_keys, (list, tuple, set)):
        required_keys.extend(str(key) for key in meta_keys)

    schema = req.metadata.get("schema")
    if isinstance(schema, dict):
        schema_req = schema.get("required")
        if isinstance(schema_req, list):
            required_keys.extend(str(key) for key in schema_req)

    if required_keys:
        if not isinstance(parsed, dict):
            return True
        if any(key not in parsed for key in required_keys):
            return True

    return False


def _check_truncated(result: ProviderResult) -> bool:
    """Check 4 (TRUNCATED): detect length-based truncation from finish_reason."""
    return result.finish_reason is not None and result.finish_reason.lower() == "length"


def _check_repetition(text: str) -> bool:
    """Check 5 (REPETITION): flag responses with repeated 4-gram ratio > 0.5."""
    words = text.lower().split()
    total_ngrams = len(words) - 3
    if total_ngrams <= 0:
        return False

    unique_ngrams = len({tuple(words[i : i + 4]) for i in range(total_ngrams)})
    repeated_ratio = (total_ngrams - unique_ngrams) / total_ngrams
    return repeated_ratio > 0.5


def _detect_dominant_script(sample: str) -> str | None:
    """Classify dominant writing script in a bounded text sample."""
    counts: dict[str, int] = {
        "latin": 0,
        "cyrillic": 0,
        "arabic": 0,
        "devanagari": 0,
        "cjk": 0,
        "hangul": 0,
    }
    for ch in sample:
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("\u00c0" <= ch <= "\u024f"):
            counts["latin"] += 1
        elif "\u0400" <= ch <= "\u04ff":
            counts["cyrillic"] += 1
        elif "\u0600" <= ch <= "\u06ff":
            counts["arabic"] += 1
        elif "\u0900" <= ch <= "\u097f":
            counts["devanagari"] += 1
        elif ("\u4e00" <= ch <= "\u9fff") or ("\u3040" <= ch <= "\u30ff"):
            counts["cjk"] += 1
        elif "\uac00" <= ch <= "\ud7af":
            counts["hangul"] += 1

    best_script = max(counts, key=lambda name: counts[name])
    if counts[best_script] < 3:
        return None
    return best_script


def _detect_latin_language(sample: str) -> str | None:
    """Identify common Latin-script languages via stopword frequency."""
    words = _LATIN_WORD_RE.findall(sample.lower())
    if len(words) < 4:
        return None

    scores: dict[str, int] = {
        lang: sum(1 for word in words if word in stopwords)
        for lang, stopwords in _LATIN_STOPWORDS.items()
    }
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    top_lang, top_score = ranked[0]
    second_score = ranked[1][1]
    if top_score < 2 or top_score == second_score:
        return None
    return top_lang


def _check_lang_mismatch(
    prompt: str,
    output: str,
    task_class: str,
    req: RouteRequest,
    analysis: AnalysisResult,
) -> bool:
    """Check 6 (LANG_MISMATCH): pure-Python script and stopword language check."""
    if "translat" in task_class or "translat" in analysis.intent.lower():
        return False
    if bool(req.metadata.get("is_translation", False)):
        return False

    prompt_sample = prompt.strip()[:1000]
    output_sample = output.strip()[:1000]
    if not prompt_sample or not output_sample:
        return False

    prompt_script = _detect_dominant_script(prompt_sample)
    output_script = _detect_dominant_script(output_sample)
    if prompt_script is None or output_script is None:
        return False

    if prompt_script != output_script:
        return True

    if prompt_script == "latin" and task_class != TaskClass.CODE.value:
        output_lang = _detect_latin_language(output_sample)
        if output_lang is None:
            return False

        expected_lang = req.metadata.get("expected_language")
        if isinstance(expected_lang, str) and expected_lang.strip():
            return output_lang != expected_lang.strip().lower()

        prompt_lang = _detect_latin_language(prompt_sample)
        if prompt_lang is not None and prompt_lang != output_lang:
            return True

    return False


def _check_too_short(
    text: str,
    prompt_text: str,
    req: RouteRequest,
    analysis: AnalysisResult,
    task_class: str,
) -> bool:
    """Check 7 (TOO_SHORT): flag <10% expected length on summarize/code/planning_design."""
    if task_class not in _SHORT_CHECK_TASKS:
        return False

    stripped = text.strip()
    if not stripped:
        return False

    raw_expected = req.metadata.get("expected_length")
    if isinstance(raw_expected, (int, float)) and raw_expected > 0:
        expected_length = float(raw_expected)
    elif task_class == TaskClass.SUMMARIZE.value:
        expected_length = max(
            200.0,
            len(prompt_text) * 0.25,
            float(analysis.est_output_tokens * 4),
        )
    else:
        expected_length = max(
            _DEFAULT_EXPECTED_LENGTHS[task_class],
            float(analysis.est_output_tokens * 4),
        )

    return len(stripped) < (0.10 * expected_length)


def _check_tool_ungrounded(text: str, req: RouteRequest) -> bool:
    """Check 8 (TOOL_UNGROUNDED): verify calculator output and KB citations are present."""
    normalized_text = text.replace(",", "")

    if "calculator_result" in req.metadata and req.metadata["calculator_result"] is not None:
        calc_val = req.metadata["calculator_result"]
        candidates = {str(calc_val).strip()}
        if isinstance(calc_val, float) and calc_val.is_integer():
            candidates.add(str(int(calc_val)))

        candidates.discard("")
        if candidates and not any(
            candidate in text or candidate in normalized_text for candidate in candidates
        ):
            return True

    kb_ids = req.metadata.get("kb_source_ids")
    if isinstance(kb_ids, Sequence) and not isinstance(kb_ids, (str, bytes)):
        valid_ids = [str(item).strip().lower() for item in kb_ids if str(item).strip()]
        if valid_ids:
            text_lower = text.lower()
            if not any(source_id in text_lower for source_id in valid_ids):
                return True

    return False


async def _check_low_conf_verify(
    verifier: VerifierCallback | None,
    req: RouteRequest,
    analysis: AnalysisResult,
    result: ProviderResult,
    q_hat: float,
    task_class: str,
    profile: str,
) -> bool:
    """Check 9 (LOW_CONF_VERIFY): run optional async verifier for low-confidence tasks."""
    if verifier is None:
        return False
    if profile == PolicyProfile.ECONOMY.value:
        return False
    if q_hat >= 0.8:
        return False
    if task_class not in _VERIFY_TASKS:
        return False

    passed = await verifier(req, analysis, result)
    return not passed


class SyncGate:
    """Sub-5ms deterministic evaluation gate satisfying the Evaluator protocol."""

    def __init__(self, verifier: VerifierCallback | None = None) -> None:
        """Initialize SyncGate with an optional async verifier callback."""
        self._verifier = verifier

    async def gate(
        self,
        req: RouteRequest,
        analysis: AnalysisResult,
        result: ProviderResult,
        q_hat: float,
    ) -> GateResult:
        """Run deterministic quality checks and return a GateResult."""
        start_ns = time.perf_counter_ns()

        text = result.text
        prompt_text = _extract_prompt_text(req)
        task_class = analysis.task_class.value.lower()
        structured_required = _requires_structured_output(req, task_class)
        profile = _resolve_profile(req)

        reasons: list[str] = []
        blocking_fired = False

        def record(code: str, *, blocking: bool) -> None:
            nonlocal blocking_fired
            reasons.append(code)
            if blocking:
                blocking_fired = True

        if _check_empty(text):
            record(REASON_EMPTY, blocking=True)

        if _check_refusal(text, req):
            record(REASON_REFUSAL, blocking=True)

        if _check_schema_invalid(text, req, structured_required):
            record(REASON_SCHEMA_INVALID, blocking=True)

        if _check_truncated(result):
            record(REASON_TRUNCATED, blocking=structured_required)

        if _check_repetition(text):
            record(REASON_REPETITION, blocking=True)

        if _check_lang_mismatch(prompt_text, text, task_class, req, analysis):
            record(
                REASON_LANG_MISMATCH,
                blocking=(profile == PolicyProfile.QUALITY.value),
            )

        if _check_too_short(text, prompt_text, req, analysis, task_class):
            record(REASON_TOO_SHORT, blocking=False)

        if _check_tool_ungrounded(text, req):
            record(REASON_TOOL_UNGROUNDED, blocking=True)

        if await _check_low_conf_verify(
            self._verifier, req, analysis, result, q_hat, task_class, profile
        ):
            record(REASON_LOW_CONF_VERIFY, blocking=True)

        accept = not blocking_fired
        raw_conf = q_hat if accept else min(q_hat, 0.3)
        confidence = max(0.0, min(1.0, raw_conf))
        elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0

        # Log only safe identifiers, scores, booleans, and reason codes (never prompt/text).
        logger.debug(
            "sync_gate request_id=%s model_id=%s accept=%s confidence=%.4f "
            "q_hat=%.4f reasons=%s elapsed_ms=%.3f",
            req.request_id,
            result.model_id,
            accept,
            confidence,
            q_hat,
            reasons,
            elapsed_ms,
        )

        return GateResult(accept=accept, confidence=confidence, reasons=reasons)
