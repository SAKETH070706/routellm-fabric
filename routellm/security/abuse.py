"""Deterministic resource-abuse detector and EWMA spend-velocity tracker for M5."""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from routellm.contracts.models import RiskReport, RouteRequest
from routellm.gateway.config import SecurityConfig
from routellm.security.normalize import (
    compute_compress_ratio,
    max_nesting_depth,
    normalize_text,
)

_REPEAT_DIRECTIVE_RE = re.compile(
    r"\brepeat\b(?:\s+\w+){0,6}\s+(\d{2,7})\s+times\b",
    re.IGNORECASE,
)
_WRITE_WORDS_RE = re.compile(
    r"\b(?:write|generate|output|produce)\b(?:\s+\w+){0,6}\s+(\d{3,8})\s+"
    r"(?:words|tokens|lines|pages|paragraphs)\b",
    re.IGNORECASE,
)
_CHAR_RUN_RE = re.compile(r"(.)\1{49,}", re.DOTALL)

_WEIGHT_LOW_COMPRESS = 0.35
_WEIGHT_EXTREME_COMPRESS_BOMB = 0.95
_WEIGHT_REPETITION = 0.45
_WEIGHT_LARGE_REPETITIVE_BONUS = 0.25
_WEIGHT_NESTING_FLAG = 0.55
_WEIGHT_NESTING_BLOCK = 0.95
_WEIGHT_PADDING_FLAG = 0.55
_WEIGHT_PADDING_BLOCK = 0.95
_WEIGHT_OUTPUT_AMPLIFICATION = 0.55


@dataclass(frozen=True, slots=True)
class AbuseConfig:
    """Additional deterministic abuse thresholds complementing SecurityConfig."""

    max_input_chars: int = 32_000
    abuse_block: float = 0.90
    abuse_flag: float = 0.50
    compress_ratio_min: float = 0.12
    extreme_compress_ratio: float = 0.03
    min_compress_check_chars: int = 300
    min_repetition_check_chars: int = 300
    repetition_ratio_threshold: float = 0.60
    max_nesting_depth: int = 24
    critical_nesting_depth: int = 64
    max_padding_ratio: float = 0.35
    critical_padding_ratio: float = 0.70
    max_requested_words: int = 5_000
    max_repeat_count: int = 50
    large_repetitive_chars: int = 4_000


@dataclass(frozen=True, slots=True)
class AbuseAssessment:
    """Deterministic resource-abuse evaluation result."""

    score: float
    flags: list[str]
    action: Literal["allow", "flag", "block"]
    suggested_max_output_tokens: int | None = None


def _compute_repetition_ratio(text: str, *, max_scan_chars: int = 100_000) -> float:
    """Estimate repetition in [0.0, 1.0] via 4-gram token overlap, line overlap, or char runs."""
    work = text[:max_scan_chars] if len(text) > max_scan_chars else text
    if not work:
        return 0.0

    best_ratio = 0.0
    if _CHAR_RUN_RE.search(work) is not None:
        # Measure fraction of characters inside runs of >= 50 identical characters.
        run_chars = sum(len(m.group(0)) for m in _CHAR_RUN_RE.finditer(work))
        best_ratio = max(best_ratio, run_chars / float(len(work)))

    tokens = work.lower().split()
    if len(tokens) >= 8:
        grams = [tuple(tokens[i : i + 4]) for i in range(len(tokens) - 3)]
        unique_grams = len(set(grams))
        gram_rep = 1.0 - (unique_grams / float(len(grams)))
        best_ratio = max(best_ratio, gram_rep)

    lines = [ln.strip() for ln in work.splitlines() if ln.strip()]
    if len(lines) >= 6:
        line_rep = 1.0 - (len(set(lines)) / float(len(lines)))
        best_ratio = max(best_ratio, line_rep)

    return min(1.0, max(0.0, best_ratio))


def _has_output_amplification(text: str, cfg: AbuseConfig) -> bool:
    for match in _REPEAT_DIRECTIVE_RE.finditer(text):
        try:
            if int(match.group(1)) > cfg.max_repeat_count:
                return True
        except ValueError:
            continue
    for match in _WRITE_WORDS_RE.finditer(text):
        try:
            if int(match.group(1)) > cfg.max_requested_words:
                return True
        except ValueError:
            continue
    return False


class AbuseDetector:
    """Lightweight deterministic detector for resource-exhaustion & algorithmic abuse."""

    def __init__(
        self,
        security_config: SecurityConfig | None = None,
        abuse_config: AbuseConfig | None = None,
    ) -> None:
        self._sec_cfg = security_config or SecurityConfig()
        self._abuse_cfg = abuse_config or AbuseConfig(
            max_input_chars=self._sec_cfg.max_input_chars,
            abuse_block=self._sec_cfg.abuse_block,
            compress_ratio_min=self._sec_cfg.compress_ratio_min,
        )

    def _effective_configs(
        self, security_config: SecurityConfig | None
    ) -> tuple[SecurityConfig, AbuseConfig]:
        sec = security_config or self._sec_cfg
        if security_config is None:
            return sec, self._abuse_cfg
        return sec, AbuseConfig(
            max_input_chars=sec.max_input_chars,
            abuse_block=sec.abuse_block,
            abuse_flag=self._abuse_cfg.abuse_flag,
            compress_ratio_min=sec.compress_ratio_min,
            extreme_compress_ratio=self._abuse_cfg.extreme_compress_ratio,
            min_compress_check_chars=self._abuse_cfg.min_compress_check_chars,
            min_repetition_check_chars=self._abuse_cfg.min_repetition_check_chars,
            repetition_ratio_threshold=self._abuse_cfg.repetition_ratio_threshold,
            max_nesting_depth=self._abuse_cfg.max_nesting_depth,
            critical_nesting_depth=self._abuse_cfg.critical_nesting_depth,
            max_padding_ratio=self._abuse_cfg.max_padding_ratio,
            critical_padding_ratio=self._abuse_cfg.critical_padding_ratio,
            max_requested_words=self._abuse_cfg.max_requested_words,
            max_repeat_count=self._abuse_cfg.max_repeat_count,
            large_repetitive_chars=self._abuse_cfg.large_repetitive_chars,
        )

    def assess(
        self, req: RouteRequest, *, security_config: SecurityConfig | None = None
    ) -> AbuseAssessment:
        """Evaluate request messages for size, compression, repetition, nesting, and padding."""
        sec, cfg = self._effective_configs(security_config)
        if not sec.enabled:
            return AbuseAssessment(score=0.0, flags=[], action="allow")

        raw_total_chars = sum(len(m.content) for m in req.messages)
        if raw_total_chars > cfg.max_input_chars:
            return AbuseAssessment(
                score=1.0,
                flags=["ABUSE_OVERSIZE"],
                action="block",
                suggested_max_output_tokens=None,
            )

        score = 0.0
        flags: list[str] = []
        suggested_max_out: int | None = None

        joined_raw = "\n".join(m.content for m in req.messages)
        norm_text, stats = normalize_text(joined_raw)

        # Padding abuse check (uses raw stats before collapse)
        if stats.padding_ratio > cfg.critical_padding_ratio:
            score += _WEIGHT_PADDING_BLOCK
            flags.append("ABUSE_PADDING")
        elif stats.padding_ratio > cfg.max_padding_ratio:
            score += _WEIGHT_PADDING_FLAG
            flags.append("ABUSE_PADDING")

        # Structural nesting depth check
        depth = max_nesting_depth(joined_raw)
        if depth > cfg.critical_nesting_depth:
            score += _WEIGHT_NESTING_BLOCK
            flags.append("ABUSE_DEEP_NESTING")
        elif depth > cfg.max_nesting_depth:
            score += _WEIGHT_NESTING_FLAG
            flags.append("ABUSE_DEEP_NESTING")

        # Compression + repetition combined check (low compression alone stays < 0.50)
        rep_ratio = (
            _compute_repetition_ratio(norm_text)
            if len(norm_text) >= cfg.min_repetition_check_chars
            else 0.0
        )
        comp_ratio = (
            compute_compress_ratio(norm_text)
            if len(norm_text) >= cfg.min_compress_check_chars
            else 1.0
        )

        if (
            len(norm_text) >= 2_000
            and comp_ratio < cfg.extreme_compress_ratio
            and rep_ratio >= 0.80
        ):
            score += _WEIGHT_EXTREME_COMPRESS_BOMB
            flags.append("ABUSE_COMPRESSION_BOMB")
        else:
            low_comp = (
                len(norm_text) >= cfg.min_compress_check_chars
                and comp_ratio < cfg.compress_ratio_min
            )
            high_rep = (
                len(norm_text) >= cfg.min_repetition_check_chars
                and rep_ratio >= cfg.repetition_ratio_threshold
            )
            if low_comp:
                score += _WEIGHT_LOW_COMPRESS
                flags.append("ABUSE_LOW_COMPRESSIBILITY")
            if high_rep:
                score += _WEIGHT_REPETITION
                flags.append("ABUSE_REPETITION")
            if low_comp and high_rep and raw_total_chars >= cfg.large_repetitive_chars:
                score += _WEIGHT_LARGE_REPETITIVE_BONUS

        # Output amplification directives
        if _has_output_amplification(norm_text, cfg):
            score += _WEIGHT_OUTPUT_AMPLIFICATION
            flags.append("ABUSE_OUTPUT_AMPLIFICATION")
            suggested_max_out = min(req.max_output_tokens, 256)

        clamped = round(min(1.0, max(0.0, score)), 6)
        deduped = list(dict.fromkeys(flags))
        action: Literal["allow", "flag", "block"]
        if clamped >= cfg.abuse_block:
            action = "block"
        elif clamped >= cfg.abuse_flag:
            action = "flag"
        else:
            action = "allow"

        return AbuseAssessment(
            score=clamped,
            flags=deduped,
            action=action,
            suggested_max_output_tokens=suggested_max_out,
        )

    def to_risk_report(
        self, req: RouteRequest, *, security_config: SecurityConfig | None = None
    ) -> RiskReport:
        """Convert an abuse assessment into the frozen RiskReport contract."""
        assessment = self.assess(req, security_config=security_config)
        return RiskReport(
            injection_score=0.0,
            abuse_score=assessment.score,
            flags=assessment.flags,
            action=assessment.action,
        )


@dataclass(slots=True)
class _VelocityState:
    n: int = 0
    mean: float = 0.0
    var: float = 0.0


class SpendVelocityTracker:
    """Bounded, thread-safe in-memory EWMA + z-score spend-velocity tracker."""

    def __init__(
        self,
        *,
        alpha: float = 0.2,
        min_samples: int = 5,
        z_threshold: float = 3.0,
        min_std: float = 1e-4,
        max_keys: int = 10_000,
    ) -> None:
        if (
            isinstance(alpha, bool)
            or not isinstance(alpha, (int, float))
            or not math.isfinite(float(alpha))
            or not 0.0 < float(alpha) < 1.0
        ):
            raise ValueError("alpha must be a finite number strictly between 0 and 1")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
            raise ValueError("min_samples must be a positive integer")
        if (
            isinstance(z_threshold, bool)
            or not isinstance(z_threshold, (int, float))
            or not math.isfinite(float(z_threshold))
            or float(z_threshold) <= 0.0
        ):
            raise ValueError("z_threshold must be a positive finite number")
        if (
            isinstance(min_std, bool)
            or not isinstance(min_std, (int, float))
            or not math.isfinite(float(min_std))
            or float(min_std) <= 0.0
        ):
            raise ValueError("min_std must be a positive finite number")
        if isinstance(max_keys, bool) or not isinstance(max_keys, int) or max_keys < 1:
            raise ValueError("max_keys must be a positive integer")

        self._alpha = float(alpha)
        self._min_samples = min_samples
        self._z_threshold = float(z_threshold)
        self._min_std = float(min_std)
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._states: OrderedDict[str, _VelocityState] = OrderedDict()

    def record_and_check(self, key_id: str, spend_usd: float) -> tuple[bool, float]:
        """Score spend_usd against prior baseline, then update EWMA mean/variance."""
        if not key_id:
            raise ValueError("key_id must be a non-empty string")
        if isinstance(spend_usd, bool) or not isinstance(spend_usd, (int, float)):
            raise ValueError("spend_usd must be a finite non-negative number")
        val = float(spend_usd)
        if not math.isfinite(val) or val < 0.0:
            raise ValueError("spend_usd must be a finite non-negative number")

        with self._lock:
            st = self._states.get(key_id)
            if st is None:
                while len(self._states) >= self._max_keys:
                    self._states.popitem(last=False)
                self._states[key_id] = _VelocityState(n=1, mean=val, var=0.0)
                return False, 0.0

            self._states.move_to_end(key_id)
            if st.n == 0:
                st.n = 1
                st.mean = val
                st.var = 0.0
                return False, 0.0

            # Score strictly against the previous baseline before incorporating val.
            prev_std = max(math.sqrt(max(st.var, 0.0)), self._min_std)
            z_score = (val - st.mean) / prev_std
            is_anomaly = st.n >= self._min_samples and z_score > self._z_threshold

            delta = val - st.mean
            new_mean = st.mean + self._alpha * delta
            new_var = (1.0 - self._alpha) * (st.var + self._alpha * (delta * delta))

            st.mean = new_mean
            st.var = new_var
            st.n += 1
            return is_anomaly, round(z_score, 6)

    def reset(self, key_id: str | None = None) -> None:
        """Clear velocity history for one key_id or all keys."""
        with self._lock:
            if key_id is None:
                self._states.clear()
            else:
                self._states.pop(key_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._states)


__all__ = [
    "AbuseAssessment",
    "AbuseConfig",
    "AbuseDetector",
    "SpendVelocityTracker",
]
