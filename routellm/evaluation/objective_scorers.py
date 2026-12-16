"""Pure-Python offline objective scorers for RouteLLM Module M4."""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

_BOXED_RE = re.compile(r"\\boxed\{([^{}]+)\}")
_GSM8K_FINAL_RE = re.compile(r"####\s*([^\n]+)")
_NUMBER_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:/\d+)?")

_EXPLICIT_MCQ_RE = re.compile(
    r"(?:answer|choice|option|selected)\s*(?:is|:|=)\s*[\(\[]?([A-Ea-e])[\)\]]?(?:\b|[.)])",
    re.IGNORECASE,
)
_STANDALONE_MCQ_RE = re.compile(r"(?:^|[\s(\[])([A-E])(?:$|[\s).,:;\]])")
_SINGLE_LETTER_RE = re.compile(r"^\s*[\(\[]?([A-Ea-e])[\)\].]?\s*$")

_CODE_FENCE_RE = re.compile(
    r"```(?:python|py)?\s*\n(.*?)```",
    re.DOTALL | re.IGNORECASE,
)
_JSON_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n(.*?)\n?\s*```\s*$",
    re.DOTALL | re.IGNORECASE,
)


class ObjectiveScoreResult(BaseModel):
    """Normalized result produced by an offline deterministic scorer."""

    passed: bool
    score: float = Field(ge=0.0, le=1.0)
    scorer: str
    detail: str = ""


def _parse_numeric_token(token: str) -> float | None:
    """Convert a matched numeric or simple-fraction token into a finite float."""
    cleaned = token.replace(",", "").strip()
    if not cleaned:
        return None
    if "/" in cleaned:
        parts = cleaned.split("/")
        if len(parts) != 2:
            return None
        try:
            numerator = float(parts[0])
            denominator = float(parts[1])
        except ValueError:
            return None
        if denominator == 0.0:
            return None
        value = numerator / denominator
    else:
        try:
            value = float(cleaned)
        except ValueError:
            return None

    return value if math.isfinite(value) else None


def _extract_final_number(text: str) -> float | None:
    """Extract the final numerical value from GSM8K/boxed markers or prose."""
    for pattern in (_GSM8K_FINAL_RE, _BOXED_RE):
        matches = pattern.findall(text)
        if matches:
            inner_numbers = _NUMBER_RE.findall(matches[-1])
            if inner_numbers:
                parsed = _parse_numeric_token(inner_numbers[-1])
                if parsed is not None:
                    return parsed

    all_numbers = _NUMBER_RE.findall(text)
    for token in reversed(all_numbers):
        parsed = _parse_numeric_token(token)
        if parsed is not None:
            return parsed
    return None


def score_math(
    response_text: str,
    expected_answer: str,
    tol: float = 1e-4,
) -> ObjectiveScoreResult:
    """Extract the final number from response_text and compare against expected_answer."""
    expected_val = _extract_final_number(expected_answer)
    if expected_val is None:
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="math",
            detail="invalid_expected_answer",
        )

    actual_val = _extract_final_number(response_text)
    if actual_val is None:
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="math",
            detail="no_number_found",
        )

    matched = abs(actual_val - expected_val) <= tol
    return ObjectiveScoreResult(
        passed=matched,
        score=1.0 if matched else 0.0,
        scorer="math",
        detail="match" if matched else "numeric_mismatch",
    )


def _extract_mcq_choice(text: str) -> str | None:
    """Extract an A-E multiple-choice letter using explicit markers or option tokens."""
    stripped_match = _SINGLE_LETTER_RE.match(text)
    if stripped_match:
        return stripped_match.group(1).upper()

    explicit_matches = _EXPLICIT_MCQ_RE.findall(text)
    if explicit_matches:
        return str(explicit_matches[-1]).upper()

    standalone_matches = _STANDALONE_MCQ_RE.findall(text)
    if standalone_matches:
        return str(standalone_matches[-1]).upper()

    return None


def score_mcq(response_text: str, expected_choice: str) -> ObjectiveScoreResult:
    """Extract selected option letter (A-E) and compare case-insensitively."""
    expected_normalized = _extract_mcq_choice(expected_choice)
    if expected_normalized is None:
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="mcq",
            detail="invalid_expected_choice",
        )

    actual_choice = _extract_mcq_choice(response_text)
    if actual_choice is None:
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="mcq",
            detail="no_choice_found",
        )

    matched = actual_choice == expected_normalized
    return ObjectiveScoreResult(
        passed=matched,
        score=1.0 if matched else 0.0,
        scorer="mcq",
        detail="match" if matched else "choice_mismatch",
    )


def _values_equal_strict(actual: Any, expected: Any) -> bool:
    """Compare JSON values while preventing bool/int equality surprises."""
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    return bool(actual == expected)


def score_json(
    response_text: str,
    required_keys: list[str] | None = None,
    expected_values: dict[str, Any] | None = None,
) -> ObjectiveScoreResult:
    """Validate JSON syntax, required keys, and optional exact key-value pairs."""
    candidate = response_text.strip()
    fence_match = _JSON_FENCE_RE.match(candidate)
    if fence_match:
        candidate = fence_match.group(1).strip()

    try:
        parsed = json.loads(candidate)
    except (json.JSONDecodeError, TypeError):
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="json",
            detail="invalid_json",
        )

    if (required_keys is not None or expected_values is not None) and not isinstance(parsed, dict):
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="json",
            detail="expected_json_object",
        )

    if required_keys and any(key not in parsed for key in required_keys):
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="json",
            detail="missing_required_keys",
        )

    if expected_values:
        for key, expected_val in expected_values.items():
            if key not in parsed or not _values_equal_strict(parsed[key], expected_val):
                return ObjectiveScoreResult(
                    passed=False,
                    score=0.0,
                    scorer="json",
                    detail="value_mismatch",
                )

    return ObjectiveScoreResult(
        passed=True,
        score=1.0,
        scorer="json",
        detail="match",
    )


def _extract_python_code(response_text: str) -> str:
    """Strip markdown code fences if present, returning raw Python source."""
    matches = _CODE_FENCE_RE.findall(response_text)
    if matches:
        return str(matches[0]).strip()
    return response_text.strip()


def score_code(
    response_text: str,
    test_code: str,
    timeout_s: float = 2.0,
) -> ObjectiveScoreResult:
    """Run extracted Python code against test_code inside an isolated subprocess."""
    code = _extract_python_code(response_text)
    if not code:
        return ObjectiveScoreResult(
            passed=False,
            score=0.0,
            scorer="code",
            detail="empty_code",
        )

    combined_source = f"{code}\n\n{test_code}\n"
    with tempfile.TemporaryDirectory() as tmpdir:
        script_path = Path(tmpdir) / "test_submission.py"
        script_path.write_text(combined_source, encoding="utf-8")

        try:
            proc = subprocess.run(
                [sys.executable, str(script_path)],
                cwd=tmpdir,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ObjectiveScoreResult(
                passed=False,
                score=0.0,
                scorer="code",
                detail="timeout",
            )

    if proc.returncode == 0:
        return ObjectiveScoreResult(
            passed=True,
            score=1.0,
            scorer="code",
            detail="passed",
        )

    detail = "syntax_error" if "SyntaxError" in proc.stderr else "test_failed"
    return ObjectiveScoreResult(
        passed=False,
        score=0.0,
        scorer="code",
        detail=detail,
    )
