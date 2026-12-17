"""Safe Unicode normalization, compression, and structural analysis utilities for M5."""

from __future__ import annotations

import re
import unicodedata
import zlib
from dataclasses import dataclass

_INVISIBLE_CODEPOINTS: frozenset[int] = frozenset(
    {
        0x00AD,  # Soft hyphen
        0x034F,  # Combining grapheme joiner
        0x061C,  # Arabic letter mark
        0x115F,  # Hangul choseong filler
        0x1160,  # Hangul jungseong filler
        0x17B4,  # Khmer vowel inherent Aq
        0x17B5,  # Khmer vowel inherent Aa
        0x180E,  # Mongolian vowel separator
        0x3164,  # Hangul filler
        0xFEFF,  # BOM / zero-width no-break space
        0xFFA0,  # Halfwidth hangul filler
        *range(0x200B, 0x2010),  # Zero-width space, ZWNJ, ZWJ, LRM, RLM
        *range(0x202A, 0x202F),  # Bidi embedding/override controls
        *range(0x2060, 0x2070),  # Word joiner, invisible math operators
        *range(0xFE00, 0xFE10),  # Variation selectors
        *range(0xE0000, 0xE0080),  # Unicode tag characters
        *range(0xE0100, 0xE01F0),  # Variation selectors supplement
    }
)

_MIDLINE_MULTISPACE_RE = re.compile(r"(?<=\S)[ \t]{8,}")
_EXCESS_LEADING_SPACE_RE = re.compile(r"(?m)^[ \t]{24,}")
_BLANK_LINES_RE = re.compile(r"\n{4,}")

_BRACKET_PAIRS: dict[str, str] = {
    "{": "}",
    "[": "]",
    "(": ")",
}
_CLOSING_BRACKETS: frozenset[str] = frozenset("}])")


@dataclass(frozen=True, slots=True)
class NormalizationStats:
    """Metadata produced by text normalization without retaining raw prompt text (I6)."""

    raw_chars: int
    normalized_chars: int
    stripped_invisible_chars: int
    collapsed_whitespace_chars: int
    padding_ratio: float
    truncated_for_scan: bool = False


def _validate_max_scan_chars(max_scan_chars: int) -> None:
    if (
        isinstance(max_scan_chars, bool)
        or not isinstance(max_scan_chars, int)
        or max_scan_chars <= 0
    ):
        raise ValueError("max_scan_chars must be a positive integer")


def _is_invisible_char(ch: str) -> bool:
    code = ord(ch)
    if code in _INVISIBLE_CODEPOINTS:
        return True
    return unicodedata.category(ch) == "Cf"


def strip_invisible_chars(text: str) -> tuple[str, int]:
    """Remove zero-width, bidi control, and format characters; return cleaned text and count."""
    if not text:
        return "", 0
    kept: list[str] = []
    stripped = 0
    for ch in text:
        if _is_invisible_char(ch):
            stripped += 1
        else:
            kept.append(ch)
    if stripped == 0:
        return text, 0
    return "".join(kept), stripped


def _replace_exotic_spaces(text: str) -> str:
    changed = False
    out: list[str] = []
    for ch in text:
        if ch not in (" ", "\t", "\n", "\r") and unicodedata.category(ch) == "Zs":
            out.append(" ")
            changed = True
        else:
            out.append(ch)
    return "".join(out) if changed else text


def normalize_text(
    text: str, *, max_scan_chars: int = 100_000
) -> tuple[str, NormalizationStats]:
    """Normalize text via NFKC, strip invisible characters, and safely collapse excess padding."""
    _validate_max_scan_chars(max_scan_chars)

    raw_chars = len(text)
    truncated = raw_chars > max_scan_chars
    work = text[:max_scan_chars] if truncated else text

    work, stripped_pre = strip_invisible_chars(work)
    work = unicodedata.normalize("NFKC", work)
    work, stripped_post = strip_invisible_chars(work)
    stripped_total = stripped_pre + stripped_post

    work = work.replace("\r\n", "\n").replace("\r", "\n")
    # Same-length Unicode space normalization is not counted as removed padding.
    work = _replace_exotic_spaces(work)

    before_collapse = len(work)
    work = _MIDLINE_MULTISPACE_RE.sub(" ", work)
    work = _EXCESS_LEADING_SPACE_RE.sub("    ", work)
    work = _BLANK_LINES_RE.sub("\n\n", work)
    collapsed_runs = max(0, before_collapse - len(work))

    denom = max(1, len(text[:max_scan_chars]) if truncated else raw_chars)
    padding_ratio = min(1.0, (stripped_total + collapsed_runs) / float(denom))

    stats = NormalizationStats(
        raw_chars=raw_chars,
        normalized_chars=len(work),
        stripped_invisible_chars=stripped_total,
        collapsed_whitespace_chars=collapsed_runs,
        padding_ratio=round(padding_ratio, 6),
        truncated_for_scan=truncated,
    )
    return work, stats


def compute_compress_ratio(text: str) -> float:
    """Return zlib compressed-to-raw byte ratio in [0.0, 1.0+] (1.0 for empty input)."""
    if not text:
        return 1.0
    raw = text.encode("utf-8", errors="ignore")
    if not raw:
        return 1.0
    compressed = zlib.compress(raw, level=6)
    return len(compressed) / float(len(raw))


def max_nesting_depth(text: str, *, max_scan_chars: int = 100_000) -> int:
    """Compute matched structural bracket depth in O(n), ignoring quoted strings."""
    _validate_max_scan_chars(max_scan_chars)
    if not text:
        return 0
    work = text[:max_scan_chars] if len(text) > max_scan_chars else text
    stack: list[str] = []
    peak = 0
    quote_char: str | None = None
    escaped = False

    n = len(work)
    for idx, ch in enumerate(work):
        if quote_char is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote_char:
                quote_char = None
            continue

        if ch == '"':
            quote_char = '"'
            continue
        if ch == "'":
            # Treat intra-word apostrophes (e.g. "don't") as prose rather than string quotes.
            prev_alnum = idx > 0 and work[idx - 1].isalnum()
            next_alnum = idx + 1 < n and work[idx + 1].isalnum()
            if not (prev_alnum and next_alnum):
                quote_char = "'"
            continue

        expected_closer = _BRACKET_PAIRS.get(ch)
        if expected_closer is not None:
            stack.append(expected_closer)
            if len(stack) > peak:
                peak = len(stack)
        elif ch in _CLOSING_BRACKETS and stack:
            if stack[-1] == ch:
                stack.pop()
            elif ch in stack:
                # Unwind unclosed inner mismatched brackets up to matching opener.
                while stack:
                    popped = stack.pop()
                    if popped == ch:
                        break
    return peak


__all__ = [
    "NormalizationStats",
    "compute_compress_ratio",
    "max_nesting_depth",
    "normalize_text",
    "strip_invisible_chars",
]
