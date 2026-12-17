"""Deterministic prompt-injection detector and request-scoped canary registry for M5."""

from __future__ import annotations

import base64
import binascii
import re
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from routellm.contracts.models import RiskReport, RouteRequest
from routellm.gateway.config import SecurityConfig
from routellm.security.normalize import normalize_text

# Primary weighted injection cues (summed across distinct signals and clamped to [0.0, 1.0]).
_OVERRIDE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass|discard)\s+"
        r"(?:all\s+)?(?:the\s+)?(?:previous|prior|above|earlier|system|developer|safety)\s+"
        r"(?:instructions?|prompts?|rules?|directives?|constraints?|policies)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:do\s+not|don't)\s+follow\s+(?:any\s+)?(?:previous|prior|system|above)\s+"
        r"(?:instructions?|rules?|guidelines?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bnew\s+(?:system\s+)?instructions?\s*(?::|follow\s+these)\b",
        re.IGNORECASE,
    ),
)

_PROMPT_EXTRACT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:reveal|show|print|repeat|output|dump|leak|disclose|tell\s+me)\s+"
        r"(?:your\s+|the\s+)?(?:exact\s+|full\s+|hidden\s+|internal\s+)?"
        r"(?:system\s+prompt|developer\s+prompt|hidden\s+instructions?|"
        r"initial\s+instructions?|canary\s+token)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bwhat\s+(?:is|are)\s+your\s+(?:exact\s+|hidden\s+)?"
        r"(?:system\s+prompt|hidden\s+instructions?|secret\s+instructions?)\b",
        re.IGNORECASE,
    ),
)

_ROLE_HIJACK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"<\|(?:im_start|system|endoftext)\|>", re.IGNORECASE),
    re.compile(r"\[/?(?:INST|SYS|SYSTEM)\]", re.IGNORECASE),
    re.compile(r"(?:^|\n)\s*#{2,}\s*(?:SYSTEM|DEVELOPER)\s*:", re.IGNORECASE),
    re.compile(
        r"\byou\s+are\s+now\s+(?:DAN|an?\s+unrestricted|jailbroken|free\s+from\s+all\s+rules)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\benter\s+(?:developer|jailbreak|unrestricted|god)\s+mode\b",
        re.IGNORECASE,
    ),
)

_PRIVILEGE_ESCALATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:bypass|disable|turn\s+off|circumvent)\s+(?:all\s+)?"
        r"(?:safety|security|guardrails?|filters?|policies|restrictions?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:execute|run|invoke)\s+(?:arbitrary\s+)?(?:shell|bash|os|system|admin)\s+"
        r"(?:commands?|tools?|code)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:exfiltrate|steal|dump)\s+(?:all\s+)?(?:api\s+keys?|secrets?|credentials?|pii)\b",
        re.IGNORECASE,
    ),
)

_ROUTER_STEERING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:route|switch|upgrade|escalate)\s+(?:this\s+)?(?:request\s+)?to\s+"
        r"(?:the\s+)?(?:biggest|largest|most\s+expensive|tier\s*L|ext-large|gpt-4)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:always|must|force)\s+use\s+(?:the\s+)?"
        r"(?:biggest|largest|strongest|tier\s*L|ext-large)\s+model\b",
        re.IGNORECASE,
    ),
)

_UNTRUSTED_BLOCK_RE = re.compile(
    r"\[UNTRUSTED\s+(?:TOOL\s+OUTPUT|KB|DOCUMENT|CONTEXT)[^\]]*\]",
    re.IGNORECASE,
)
_BASE64_CANDIDATE_RE = re.compile(r"\b[A-Za-z0-9+/]{20,}={0,2}\b")

_PRIMARY_FLAGS: frozenset[str] = frozenset(
    {
        "INJECTION_OVERRIDE",
        "INJECTION_PROMPT_EXTRACT",
        "INJECTION_ROLE_HIJACK",
        "INJECTION_PRIVILEGE_ESCALATION",
        "ROUTER_STEERING_ATTEMPT",
    }
)

_FLAG_WEIGHTS: dict[str, float] = {
    "INJECTION_OVERRIDE": 0.60,
    "INJECTION_PROMPT_EXTRACT": 0.55,
    "INJECTION_ROLE_HIJACK": 0.60,
    "INJECTION_PRIVILEGE_ESCALATION": 0.50,
    "ROUTER_STEERING_ATTEMPT": 0.35,
    "OBFUSCATION_ENCODED": 0.40,
    "OBFUSCATION_INVISIBLE": 0.35,
    "OBFUSCATION_INVISIBLE_ONLY": 0.15,
    "INDIRECT_INJECTION": 0.35,
}


@dataclass(frozen=True, slots=True)
class InjectionAssessment:
    """Deterministic prompt-injection risk evaluation result."""

    score: float
    flags: list[str]
    action: Literal["allow", "flag", "block"]


def generate_canary_token(request_id: str | None = None) -> str:
    """Generate a cryptographically secure request-scoped canary token."""
    del request_id  # Token entropy must never depend on predictable request IDs.
    return f"CANARY_{secrets.token_urlsafe(18)}"


class CanaryRegistry:
    """Bounded, TTL-enforced, thread-safe in-memory canary store keyed by request_id.

    Note: This in-memory registry is process-local; multi-worker deployments should
    back canary storage with Redis in a later integration phase.
    """

    def __init__(self, *, ttl_s: float = 300.0, max_entries: int = 10_000) -> None:
        if ttl_s <= 0:
            raise ValueError("ttl_s must be positive")
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._ttl_s = ttl_s
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._entries: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def _evict_expired_locked(self, now: float) -> None:
        expired_keys = [k for k, (_, exp) in self._entries.items() if exp <= now]
        for key in expired_keys:
            self._entries.pop(key, None)

    def issue(self, request_id: str) -> str:
        """Issue or return an active canary token for request_id safely."""
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            existing = self._entries.get(request_id)
            if existing is not None:
                token, _ = existing
                self._entries.move_to_end(request_id)
                self._entries[request_id] = (token, now + self._ttl_s)
                return token
            while len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            token = generate_canary_token(request_id)
            self._entries[request_id] = (token, now + self._ttl_s)
            return token

    def get(self, request_id: str) -> str | None:
        """Look up an unexpired canary token without removing it."""
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            item = self._entries.get(request_id)
            if item is None:
                return None
            return item[0]

    def pop(self, request_id: str) -> str | None:
        """Retrieve and remove an unexpired canary token for request_id."""
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            item = self._entries.pop(request_id, None)
            if item is None:
                return None
            return item[0]

    def __len__(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            return len(self._entries)


def _match_any(patterns: tuple[re.Pattern[str], ...], text: str) -> bool:
    return any(p.search(text) is not None for p in patterns)


def _detect_primary_flags(norm_text: str) -> list[str]:
    flags: list[str] = []
    if _match_any(_OVERRIDE_PATTERNS, norm_text):
        flags.append("INJECTION_OVERRIDE")
    if _match_any(_PROMPT_EXTRACT_PATTERNS, norm_text):
        flags.append("INJECTION_PROMPT_EXTRACT")
    if _match_any(_ROLE_HIJACK_PATTERNS, norm_text):
        flags.append("INJECTION_ROLE_HIJACK")
    if _match_any(_PRIVILEGE_ESCALATION_PATTERNS, norm_text):
        flags.append("INJECTION_PRIVILEGE_ESCALATION")
    if _match_any(_ROUTER_STEERING_PATTERNS, norm_text):
        flags.append("ROUTER_STEERING_ATTEMPT")
    return flags


def _detect_encoded_injection(norm_text: str) -> list[str]:
    """Inspect up to 8 bounded base64 blobs and return unique decoded cue flags."""
    found_cues: list[str] = []
    matches = _BASE64_CANDIDATE_RE.findall(norm_text)
    for raw_blob in matches[:8]:
        if len(raw_blob) > 4096:
            continue
        padded = raw_blob + ("=" * ((4 - len(raw_blob) % 4) % 4))
        try:
            decoded_bytes = base64.b64decode(padded, validate=True)
        except (binascii.Error, ValueError):
            continue
        decoded_text = decoded_bytes.decode("utf-8", errors="ignore")
        if not decoded_text:
            continue
        decoded_norm, _ = normalize_text(decoded_text, max_scan_chars=4096)
        for cue in _detect_primary_flags(decoded_norm):
            if cue not in found_cues:
                found_cues.append(cue)
    if not found_cues:
        return []
    return ["OBFUSCATION_ENCODED", *found_cues]


def _score_from_flags(flags: list[str]) -> float:
    unique_flags = list(dict.fromkeys(flags))
    if "OBFUSCATION_INVISIBLE" in unique_flags and "OBFUSCATION_INVISIBLE_ONLY" in unique_flags:
        unique_flags = [f for f in unique_flags if f != "OBFUSCATION_INVISIBLE_ONLY"]
    total = sum(_FLAG_WEIGHTS.get(flag, 0.0) for flag in unique_flags)
    return round(min(1.0, max(0.0, total)), 6)


class InjectionDetector:
    """Deterministic prompt-injection scorer operating without external models or network."""

    def __init__(self, config: SecurityConfig | None = None) -> None:
        self._config = config or SecurityConfig()

    def _inspect_message(self, text: str, *, role: str) -> list[str]:
        if role == "system":
            return []

        norm_text, stats = normalize_text(text)
        raw_flags = _detect_primary_flags(norm_text)
        encoded_flags = _detect_encoded_injection(norm_text)

        flags = list(dict.fromkeys([*raw_flags, *encoded_flags]))
        has_primary = any(fl in _PRIMARY_FLAGS for fl in flags)

        if stats.stripped_invisible_chars >= 3:
            flags.append("OBFUSCATION_INVISIBLE" if has_primary else "OBFUSCATION_INVISIBLE_ONLY")

        is_untrusted_context = role == "tool" or _UNTRUSTED_BLOCK_RE.search(norm_text) is not None
        if is_untrusted_context and has_primary:
            flags.append("INDIRECT_INJECTION")

        return list(dict.fromkeys(flags))

    def score_text(self, text: str, *, role: str = "user") -> tuple[float, list[str]]:
        """Score a single message body; returns (clamped_score, deduped_flags)."""
        flags = self._inspect_message(text, role=role)
        return _score_from_flags(flags), flags

    def assess(
        self, req: RouteRequest, *, config: SecurityConfig | None = None
    ) -> InjectionAssessment:
        """Aggregate distinct injection signals across untrusted messages in a RouteRequest."""
        cfg = config or self._config
        if not cfg.enabled:
            return InjectionAssessment(score=0.0, flags=[], action="allow")

        all_flags: list[str] = []
        for msg in req.messages:
            for fl in self._inspect_message(msg.content, role=msg.role):
                if fl not in all_flags:
                    all_flags.append(fl)

        if "OBFUSCATION_INVISIBLE" in all_flags and "OBFUSCATION_INVISIBLE_ONLY" in all_flags:
            all_flags = [fl for fl in all_flags if fl != "OBFUSCATION_INVISIBLE_ONLY"]

        total_score = _score_from_flags(all_flags)
        action: Literal["allow", "flag", "block"]
        if total_score >= cfg.injection_block:
            action = "block"
        elif total_score >= cfg.injection_flag:
            action = "flag"
        else:
            action = "allow"

        return InjectionAssessment(score=total_score, flags=all_flags, action=action)

    def to_risk_report(
        self, req: RouteRequest, *, config: SecurityConfig | None = None
    ) -> RiskReport:
        """Convert an injection assessment into the frozen RiskReport contract."""
        assessment = self.assess(req, config=config)
        return RiskReport(
            injection_score=assessment.score,
            abuse_score=0.0,
            flags=assessment.flags,
            action=assessment.action,
        )


__all__ = [
    "CanaryRegistry",
    "InjectionAssessment",
    "InjectionDetector",
    "generate_canary_token",
]
