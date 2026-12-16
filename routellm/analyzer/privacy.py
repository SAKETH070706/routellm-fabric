"""PII detection (regex + Verhoeff/Luhn + optional Presidio/spaCy) and redaction.

Invariants I1 & I6:
- Never log or store raw PII text; PiiSpan records offsets only.
- Placeholder mapping lives in request memory only.
- Optional spaCy and Presidio engines degrade gracefully when absent.
"""

from __future__ import annotations

import importlib
import ipaddress
import re
from dataclasses import dataclass
from typing import Any

from routellm.contracts.models import PiiSpan, PrivacyClass

# ---- Verhoeff checksum tables for Indian Aadhaar numbers ----
_VERHOEFF_D: tuple[tuple[int, ...], ...] = (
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
_VERHOEFF_P: tuple[tuple[int, ...], ...] = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def verhoeff_check(number: str) -> bool:
    """Validate 12-digit Aadhaar checksum using the Verhoeff dihedral algorithm."""
    digits = re.sub(r"\D", "", number)
    if len(digits) != 12 or digits[0] in ("0", "1"):
        return False
    c = 0
    for idx, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[idx % 8][int(ch)]]
    return c == 0


def luhn_check(number: str) -> bool:
    """Validate 13-19 digit payment card number using the Luhn mod-10 algorithm."""
    digits = re.sub(r"\D", "", number)
    if not (13 <= len(digits) <= 19) or len(set(digits)) <= 1:
        return False
    total = 0
    for idx, ch in enumerate(reversed(digits)):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_INDIAN_MOBILE_RE = re.compile(
    r"(?<!\d)(?:\+91[\-\s]?|0?)(?:[6-9]\d{4}[\-\s]?\d{5})(?!\d)"
)
_INTL_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\-\s\.]?)?(?:\(\d{2,4}\)[\-\s\.]?|\d{3}[\-\s\.])\d{3}[\-\s\.]?\d{4}(?!\d)"
)
_AADHAAR_CANDIDATE_RE = re.compile(r"(?<!\d)(?:[2-9]\d{3}[\s\-]?\d{4}[\s\-]?\d{4})(?!\d)")
_AADHAAR_CONTEXT_RE = re.compile(r"\b(?:aadhaar|aadhar|uidai)\b", re.IGNORECASE)
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d{4}[\s\-]?){3}\d{1,7}(?!\d)")
_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
_BANK_ACCT_RE = re.compile(
    r"(?:account(?:\s*(?:no|num|number|#))?|a/c|acct)\s*[:\-]?\s*(\d{9,18})\b",
    re.IGNORECASE,
)
_UPI_RE = re.compile(
    r"\b[a-zA-Z0-9._\-]{2,}@(?:upi|okicici|okhdfcbank|okaxis|oksbi|ybl|paytm|ibl|axl|apl)\b",
    re.IGNORECASE,
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_API_KEY_RE = re.compile(
    r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,}|AIza[0-9A-Za-z\-_]{20,}|"
    r"gsk_[A-Za-z0-9]{20,}|gh[po]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z\-]{10,})\b"
)
_PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
)
_ADDRESS_RE = re.compile(
    r"\b\d{1,5}\s+[A-Z][a-zA-Z0-9.\-]+(?:\s+[A-Z][a-zA-Z0-9.\-]+){0,3}\s+"
    r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Nagar|Marg|Colony)\b"
    r"(?:,\s*[A-Za-z\s]+(?:,\s*\d{5,6})?)?",
    re.IGNORECASE,
)

_RESTRICTED_KINDS: frozenset[str] = frozenset(
    {"AADHAAR", "PAN", "CREDIT_CARD", "IFSC", "BANK_ACCOUNT", "API_KEY", "PRIVATE_KEY"}
)
_SENSITIVE_KINDS: frozenset[str] = frozenset(
    {"EMAIL", "INDIAN_MOBILE", "PHONE", "UPI_ID", "IP_ADDRESS", "ADDRESS", "PERSON", "LOCATION"}
)

_PRIVACY_RANK: dict[PrivacyClass, int] = {
    PrivacyClass.PUBLIC: 0,
    PrivacyClass.INTERNAL: 1,
    PrivacyClass.SENSITIVE: 2,
    PrivacyClass.RESTRICTED: 3,
}


@dataclass(frozen=True)
class _SpanCandidate:
    kind: str
    start: int
    end: int
    priority: int


class PiiDetector:
    """Regex + checksum + optional Presidio/spaCy PII detector (offsets only)."""

    def __init__(
        self,
        enable_spacy: bool = True,
        enable_presidio: bool = True,
    ) -> None:
        self._enable_spacy = enable_spacy
        self._enable_presidio = enable_presidio
        self._spacy_nlp: Any = None
        self._spacy_loaded = False
        self._presidio_engine: Any = None
        self._presidio_loaded = False

    def _get_spacy(self) -> Any:
        if not self._enable_spacy:
            return None
        if not self._spacy_loaded:
            self._spacy_loaded = True
            try:
                spacy = importlib.import_module("spacy")
                self._spacy_nlp = spacy.load("en_core_web_sm")
            except Exception:
                self._spacy_nlp = None
        return self._spacy_nlp

    def _get_presidio(self) -> Any:
        if not self._enable_presidio:
            return None
        if not self._presidio_loaded:
            self._presidio_loaded = True
            try:
                presidio = importlib.import_module("presidio_analyzer")
                self._presidio_engine = presidio.AnalyzerEngine()
            except Exception:
                self._presidio_engine = None
        return self._presidio_engine

    @property
    def spacy_available(self) -> bool:
        return self._get_spacy() is not None

    @property
    def presidio_available(self) -> bool:
        return self._get_presidio() is not None

    def detect(
        self,
        text: str,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[PrivacyClass, list[PiiSpan], list[str]]:
        """Detect PII spans (offsets only) and classify PrivacyClass."""
        candidates: list[_SpanCandidate] = []
        has_aadhaar_kw = bool(_AADHAAR_CONTEXT_RE.search(text))

        for m in _PRIVATE_KEY_RE.finditer(text):
            candidates.append(_SpanCandidate("PRIVATE_KEY", m.start(), m.end(), 100))

        for m in _API_KEY_RE.finditer(text):
            candidates.append(_SpanCandidate("API_KEY", m.start(), m.end(), 95))

        for m in _UPI_RE.finditer(text):
            candidates.append(_SpanCandidate("UPI_ID", m.start(), m.end(), 90))

        for m in _EMAIL_RE.finditer(text):
            # Skip if already covered by UPI_ID
            candidates.append(_SpanCandidate("EMAIL", m.start(), m.end(), 85))

        for m in _PAN_RE.finditer(text):
            candidates.append(_SpanCandidate("PAN", m.start(), m.end(), 92))

        for m in _IFSC_RE.finditer(text):
            candidates.append(_SpanCandidate("IFSC", m.start(), m.end(), 90))

        for m in _BANK_ACCT_RE.finditer(text):
            candidates.append(_SpanCandidate("BANK_ACCOUNT", m.start(1), m.end(1), 90))

        for m in _CARD_CANDIDATE_RE.finditer(text):
            raw = m.group(0)
            if luhn_check(raw):
                candidates.append(_SpanCandidate("CREDIT_CARD", m.start(), m.end(), 94))

        for m in _AADHAAR_CANDIDATE_RE.finditer(text):
            raw = m.group(0)
            if verhoeff_check(raw) or has_aadhaar_kw:
                candidates.append(_SpanCandidate("AADHAAR", m.start(), m.end(), 93))

        for m in _INDIAN_MOBILE_RE.finditer(text):
            candidates.append(_SpanCandidate("INDIAN_MOBILE", m.start(), m.end(), 82))

        for m in _INTL_PHONE_RE.finditer(text):
            candidates.append(_SpanCandidate("PHONE", m.start(), m.end(), 80))

        for m in _IPV4_RE.finditer(text):
            try:
                ipaddress.IPv4Address(m.group(0))
                candidates.append(_SpanCandidate("IP_ADDRESS", m.start(), m.end(), 78))
            except ValueError:
                pass

        for m in _ADDRESS_RE.finditer(text):
            candidates.append(_SpanCandidate("ADDRESS", m.start(), m.end(), 75))

        # Optional Presidio engine
        presidio = self._get_presidio()
        if presidio is not None:
            try:
                results = presidio.analyze(
                    text=text,
                    entities=["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IP_ADDRESS"],
                    language="en",
                )
                entity_map = {
                    "EMAIL_ADDRESS": "EMAIL",
                    "PHONE_NUMBER": "PHONE",
                    "CREDIT_CARD": "CREDIT_CARD",
                    "IP_ADDRESS": "IP_ADDRESS",
                }
                for r in results:
                    if float(r.score) >= 0.7:
                        kind = entity_map.get(r.entity_type, r.entity_type)
                        candidates.append(_SpanCandidate(kind, int(r.start), int(r.end), 70))
            except Exception:
                pass

        # Optional spaCy NER for person names / street locations when reliable
        nlp = self._get_spacy()
        if nlp is not None:
            try:
                doc = nlp(text)
                for ent in doc.ents:
                    if ent.label_ == "PERSON" and len(ent.text.strip().split()) >= 2:
                        candidates.append(
                            _SpanCandidate("PERSON", ent.start_char, ent.end_char, 60)
                        )
            except Exception:
                pass

        spans = self._resolve_overlaps(candidates)
        categories = sorted({s.kind for s in spans})
        privacy = self._classify_privacy(spans, metadata)
        return privacy, spans, categories

    def _resolve_overlaps(self, candidates: list[_SpanCandidate]) -> list[PiiSpan]:
        # Higher priority and longer spans win on overlap
        ordered = sorted(
            candidates,
            key=lambda c: (-c.priority, -(c.end - c.start), c.start),
        )
        accepted: list[_SpanCandidate] = []
        for cand in ordered:
            if cand.end <= cand.start:
                continue
            overlaps = any(
                not (cand.end <= a.start or cand.start >= a.end) for a in accepted
            )
            if not overlaps:
                accepted.append(cand)
        accepted.sort(key=lambda c: c.start)
        return [PiiSpan(kind=c.kind, start=c.start, end=c.end) for c in accepted]

    def _classify_privacy(
        self, spans: list[PiiSpan], metadata: dict[str, Any] | None
    ) -> PrivacyClass:
        privacy = PrivacyClass.PUBLIC
        if metadata:
            if metadata.get("confidential") or metadata.get("internal"):
                privacy = PrivacyClass.INTERNAL
            explicit = metadata.get("privacy_class")
            if isinstance(explicit, str) and explicit in PrivacyClass.__members__:
                candidate_p = PrivacyClass(explicit)
                if _PRIVACY_RANK[candidate_p] > _PRIVACY_RANK[privacy]:
                    privacy = candidate_p

        for span in spans:
            if span.kind in _RESTRICTED_KINDS:
                return PrivacyClass.RESTRICTED
            if (
                span.kind in _SENSITIVE_KINDS
                and _PRIVACY_RANK[PrivacyClass.SENSITIVE] > _PRIVACY_RANK[privacy]
            ):
                privacy = PrivacyClass.SENSITIVE
        return privacy


class PrivacyRedactor:
    """Implements M1 Orchestrator Redactor protocol using PiiDetector spans."""

    def __init__(self, detector: PiiDetector | None = None) -> None:
        self._detector = detector or PiiDetector()

    def redact(self, text: str) -> tuple[str, dict[str, str]]:
        """Replace detected PII spans with typed placeholders; mapping stays in memory only."""
        _, spans, _ = self._detector.detect(text)
        if not spans:
            return text, {}

        counters: dict[str, int] = {}
        mapping: dict[str, str] = {}
        # Build forward using sorted non-overlapping spans
        parts: list[str] = []
        cursor = 0
        for span in spans:
            if span.start < cursor or span.end > len(text):
                continue
            parts.append(text[cursor : span.start])
            counters[span.kind] = counters.get(span.kind, 0) + 1
            placeholder = f"<{span.kind}_{counters[span.kind]}>"
            raw_val = text[span.start : span.end]
            mapping[placeholder] = raw_val
            parts.append(placeholder)
            cursor = span.end
        parts.append(text[cursor:])
        return "".join(parts), mapping

    def restore(self, text: str, mapping: dict[str, str]) -> str:
        """Restore typed placeholders back to original values for the caller."""
        if not mapping or not text:
            return text
        restored = text
        for placeholder, original in mapping.items():
            restored = restored.replace(placeholder, original)
        return restored
