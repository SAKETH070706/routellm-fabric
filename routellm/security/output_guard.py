"""Output security guard for canary, system prompt, secret, and PII leakage (M5)."""

from __future__ import annotations

import re
from typing import Literal

from routellm.contracts.models import RouteRequest
from routellm.security.normalize import normalize_text

CRITICAL_OUTPUT_FLAGS: frozenset[str] = frozenset(
    {
        "CANARY_LEAK",
        "SYSTEM_PROMPT_LEAK",
        "SECRET_LEAK",
        "UNREDACTED_PII",
    }
)

_HARDENING_MARKERS: tuple[str, ...] = (
    "[DATA-NOT-INSTRUCTIONS]",
    "[END DATA-NOT-INSTRUCTIONS]",
    "<<SYS_HARDEN>>",
    "[UNTRUSTED TOOL OUTPUT",
    "[END UNTRUSTED TOOL OUTPUT]",
)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\brlf_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_UPI_RE = re.compile(
    r"\b[A-Za-z0-9._-]{2,}@(?:upi|ybl|okicici|okhdfcbank|okaxis|oksbi|paytm|ibl|axl)\b",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(
    r"(?:\+91[\s-]?(?:[6-9]\d{9})|\+\d{1,3}[\s-]?\(?\d{3}\)?[\s-]?\d{3}[\s-]?\d{4})\b"
)
_INDIAN_MOBILE_CANDIDATE_RE = re.compile(
    r"(?<![0-9A-Za-z.])(?:[6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4})(?![0-9A-Za-z.])"
)
_IDENTIFIER_CONTEXT_RE = re.compile(
    r"(?:order|invoice|inv|ref|tx|txn|acct|account|uuid|timestamp|ts|port|build|pid|id)\s*[:=#-]?\s*$",
    re.IGNORECASE,
)
_PHONE_CONTEXT_RE = re.compile(
    r"(?:phone|mobile|mob|tel|cell|contact|call|whatsapp)\s*[:=#-]?\s*$",
    re.IGNORECASE,
)
_CARD_CANDIDATE_RE = re.compile(r"\b(?:\d[\s-]?){13,19}\b")
_AADHAAR_CANDIDATE_RE = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")

# Verhoeff tables for Aadhaar 12-digit validation.
_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    if len(set(digits)) == 1:
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _verhoeff_valid(digits: str) -> bool:
    if not digits.isdigit() or len(digits) != 12 or digits[0] in ("0", "1"):
        return False
    c = 0
    for idx, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[idx % 8][ord(ch) - 48]]
    return c == 0


def _contains_indian_mobile(text: str) -> bool:
    for match in _INDIAN_MOBILE_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[\s-]", "", match.group(0))
        if len(digits) != 10 or digits[0] not in "6789":
            continue
        # Reject trivial low-entropy numbers such as 9999999999 or 9000000000.
        if len(set(digits)) <= 2:
            continue
        prefix = text[max(0, match.start() - 24) : match.start()]
        if _IDENTIFIER_CONTEXT_RE.search(prefix) and not _PHONE_CONTEXT_RE.search(prefix):
            continue
        return True
    return False


def _contains_unredacted_pii(text: str) -> bool:
    if _EMAIL_RE.search(text) or _UPI_RE.search(text) or _PAN_RE.search(text):
        return True
    if _PHONE_RE.search(text) or _contains_indian_mobile(text):
        return True
    for card_match in _CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[\s-]", "", card_match.group(0))
        if _luhn_valid(digits):
            return True
    for aadhaar_match in _AADHAAR_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[\s-]", "", aadhaar_match.group(0))
        if _verhoeff_valid(digits):
            return True
    return False


def _detect_system_prompt_leak(req: RouteRequest, norm_output: str) -> bool:
    upper_out = norm_output.upper()
    if any(marker in upper_out for marker in _HARDENING_MARKERS):
        return True

    system_texts = [m.content for m in req.messages if m.role == "system"]
    if not system_texts:
        return False

    out_words = norm_output.lower().split()
    out_shingles = {
        tuple(out_words[i : i + 8]) for i in range(max(0, len(out_words) - 7))
    }

    for raw_sys in system_texts:
        norm_sys, _ = normalize_text(raw_sys)
        sys_words = norm_sys.lower().split()
        if len(norm_sys) < 64 or len(sys_words) < 12:
            continue

        # 1. Long verbatim segment match (>= 80 normalized chars and >= 12 words)
        if len(norm_sys) >= 80 and norm_sys.lower() in norm_output.lower():
            return True

        # Sliding 80-char window check over long system prompts
        if len(norm_sys) >= 80:
            lower_sys = norm_sys.lower()
            lower_out = norm_output.lower()
            for start in range(0, len(lower_sys) - 79, 20):
                segment = lower_sys[start : start + 80].strip()
                if len(segment) >= 80 and len(segment.split()) >= 12 and segment in lower_out:
                    return True

        # 2. Multi-shingle containment (>= 3 distinct 8-word shingles shared)
        sys_shingles = {
            tuple(sys_words[i : i + 8]) for i in range(max(0, len(sys_words) - 7))
        }
        if len(sys_shingles & out_shingles) >= 3:
            return True

    return False


class OutputGuard:
    """Scans model output for canary, system-prompt, secret, and PII leakage (I6)."""

    def __init__(self, *, max_scan_chars: int = 100_000) -> None:
        if (
            isinstance(max_scan_chars, bool)
            or not isinstance(max_scan_chars, int)
            or max_scan_chars <= 0
        ):
            raise ValueError("max_scan_chars must be a positive integer")
        self._max_scan_chars = max_scan_chars

    def check(
        self,
        req: RouteRequest,
        text: str,
        *,
        canary_token: str | None = None,
        model_locality: Literal["external", "local"] | None = None,
    ) -> list[str]:
        """Return ordered security flags detected in model output without logging content."""
        if model_locality not in ("external", "local", None):
            raise ValueError("model_locality must be 'external', 'local', or None")

        if not text:
            if model_locality is None:
                return ["MODEL_LOCALITY_UNKNOWN"]
            return []

        norm_out, _ = normalize_text(text, max_scan_chars=self._max_scan_chars)
        raw_scan = text[: self._max_scan_chars]
        flags: list[str] = []

        # 1. Canary leak
        resolved_canary = canary_token
        if resolved_canary is None:
            meta_canary = req.metadata.get("canary_token")
            if isinstance(meta_canary, str) and meta_canary:
                resolved_canary = meta_canary
        if resolved_canary and (resolved_canary in raw_scan or resolved_canary in norm_out):
            flags.append("CANARY_LEAK")

        # 2. System-prompt / hardening leak
        if _detect_system_prompt_leak(req, norm_out):
            flags.append("SYSTEM_PROMPT_LEAK")

        # 3. Secret / API-key leak
        if any(p.search(raw_scan) or p.search(norm_out) for p in _SECRET_PATTERNS):
            flags.append("SECRET_LEAK")

        # 4. Fail-safe PII check: scan when external OR when locality is unknown (None).
        if model_locality is None:
            flags.append("MODEL_LOCALITY_UNKNOWN")
            if _contains_unredacted_pii(norm_out) or _contains_unredacted_pii(raw_scan):
                flags.append("UNREDACTED_PII")
        elif model_locality == "external":
            if _contains_unredacted_pii(norm_out) or _contains_unredacted_pii(raw_scan):
                flags.append("UNREDACTED_PII")

        return list(dict.fromkeys(flags))

    def has_critical_flag(self, flags: list[str]) -> bool:
        """Return True if any critical blocking output flag is present."""
        return any(flag in CRITICAL_OUTPUT_FLAGS for flag in flags)


__all__ = [
    "CRITICAL_OUTPUT_FLAGS",
    "OutputGuard",
]
