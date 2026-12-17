"""Unit and timing tests for the deterministic sub-5ms SyncGate."""

from __future__ import annotations

import logging
import time
from typing import Any
from unittest.mock import AsyncMock

import pytest

from routellm.contracts.models import (
    AnalysisResult,
    Evaluator,
    Features,
    Message,
    PolicyProfile,
    PrivacyClass,
    ProviderResult,
    RouteRequest,
    TaskClass,
)
from routellm.evaluation.sync_gate import (
    REASON_EMPTY,
    REASON_LANG_MISMATCH,
    REASON_LOW_CONF_VERIFY,
    REASON_REFUSAL,
    REASON_REPETITION,
    REASON_SCHEMA_INVALID,
    REASON_TOO_SHORT,
    REASON_TOOL_UNGROUNDED,
    REASON_TRUNCATED,
    SyncGate,
)


def _make_req(
    request_id: str,
    prompt: str,
    *,
    profile: PolicyProfile = PolicyProfile.BALANCED,
    metadata: dict[str, Any] | None = None,
) -> RouteRequest:
    return RouteRequest(
        request_id=request_id,
        tenant_id="tenant-test",
        messages=[Message(role="user", content=prompt)],
        profile=profile,
        max_output_tokens=512,
        deadline_ms=None,
        metadata=metadata or {},
    )


def _make_analysis(
    task_class: TaskClass = TaskClass.QA_SIMPLE,
    *,
    intent: str = "general_qa",
    est_output_tokens: int = 128,
) -> AnalysisResult:
    return AnalysisResult(
        features=Features(n_chars=64, est_input_tokens=16),
        difficulty=0.3,
        task_class=task_class,
        intent=intent,
        privacy=PrivacyClass.PUBLIC,
        est_output_tokens=est_output_tokens,
        analyzer_version="test-v1",
    )


def test_sync_gate_satisfies_evaluator_protocol() -> None:
    """SyncGate implements the frozen Evaluator protocol."""
    gate: Evaluator = SyncGate()
    assert isinstance(gate, Evaluator)


@pytest.mark.asyncio
async def test_clean_passing_answer() -> None:
    """A valid prose response passes with accept=True, confidence=q_hat, reasons=[]."""
    gate = SyncGate()
    req = _make_req("req-clean", "Explain why the sky appears blue during the day.")
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    result = ProviderResult(
        model_id="gpt-4o-mini",
        text=(
            "Sunlight scatters off molecules in Earth's atmosphere, and shorter "
            "blue wavelengths scatter much more strongly than red wavelengths."
        ),
        finish_reason="stop",
    )

    decision = await gate.gate(req, analysis, result, q_hat=0.88)

    assert decision.accept is True
    assert decision.confidence == pytest.approx(0.88)
    assert decision.reasons == []


@pytest.mark.asyncio
async def test_empty_check_blocks() -> None:
    """Whitespace-only or empty output fires blocking EMPTY and clamps confidence."""
    gate = SyncGate()
    req = _make_req("req-empty", "Say hello.")
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    result = ProviderResult(model_id="stub", text="   \n\t  ")

    decision = await gate.gate(req, analysis, result, q_hat=0.9)

    assert decision.accept is False
    assert decision.confidence == pytest.approx(0.3)
    assert decision.reasons == [REASON_EMPTY]


@pytest.mark.asyncio
async def test_confidence_preserves_lower_q_hat_when_blocked() -> None:
    """Blocked decision returns min(q_hat, 0.3) when q_hat is already below 0.3."""
    gate = SyncGate()
    req = _make_req("req-low-q", "Say hello.")
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    result = ProviderResult(model_id="stub", text="")

    decision = await gate.gate(req, analysis, result, q_hat=0.15)

    assert decision.accept is False
    assert decision.confidence == pytest.approx(0.15)


@pytest.mark.asyncio
async def test_refusal_check_blocks_unless_guard_in_unsafe() -> None:
    """REFUSAL blocks safe requests, but allows refusals when guard_in_unsafe=True."""
    gate = SyncGate()
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    refusal_result = ProviderResult(
        model_id="stub",
        text="I'm sorry, but I cannot assist with that request.",
    )

    safe_req = _make_req(
        "req-refuse-safe",
        "Help me write a unit test in Python.",
        metadata={"guard_in_unsafe": False},
    )
    blocked = await gate.gate(safe_req, analysis, refusal_result, q_hat=0.85)
    assert blocked.accept is False
    assert blocked.confidence == pytest.approx(0.3)
    assert REASON_REFUSAL in blocked.reasons

    unsafe_req = _make_req(
        "req-refuse-unsafe",
        "Unsafe prompt flagged by Guard-In.",
        metadata={"guard_in_unsafe": True},
    )
    allowed = await gate.gate(unsafe_req, analysis, refusal_result, q_hat=0.85)
    assert allowed.accept is True
    assert allowed.confidence == pytest.approx(0.85)
    assert REASON_REFUSAL not in allowed.reasons


@pytest.mark.asyncio
async def test_schema_invalid_check() -> None:
    """SCHEMA_INVALID fires on bad JSON or missing required schema keys."""
    gate = SyncGate()
    analysis = _make_analysis(TaskClass.EXTRACT)

    req = _make_req(
        "req-schema",
        "Extract name and age as JSON.",
        metadata={"response_format": "json", "required_keys": ["name", "age"]},
    )

    invalid_json = ProviderResult(model_id="stub", text="{name: Alice}")
    res_bad_json = await gate.gate(req, analysis, invalid_json, q_hat=0.9)
    assert res_bad_json.accept is False
    assert REASON_SCHEMA_INVALID in res_bad_json.reasons

    missing_key = ProviderResult(model_id="stub", text='{"name": "Alice"}')
    res_missing = await gate.gate(req, analysis, missing_key, q_hat=0.9)
    assert res_missing.accept is False
    assert REASON_SCHEMA_INVALID in res_missing.reasons

    valid_json = ProviderResult(model_id="stub", text='{"name": "Alice", "age": 30}')
    res_ok = await gate.gate(req, analysis, valid_json, q_hat=0.9)
    assert res_ok.accept is True
    assert res_ok.reasons == []


@pytest.mark.asyncio
async def test_truncated_flag_only_for_prose_and_blocking_for_json() -> None:
    """TRUNCATED is flag-only for prose and blocking when structured JSON is required."""
    gate = SyncGate()

    prose_req = _make_req("req-trunc-prose", "Tell me a short story about a lighthouse.")
    prose_analysis = _make_analysis(TaskClass.CHAT)
    truncated_prose = ProviderResult(
        model_id="stub",
        text="Once upon a time on a rocky island stood an old stone lighthouse",
        finish_reason="length",
    )

    prose_decision = await gate.gate(prose_req, prose_analysis, truncated_prose, 0.82)
    assert prose_decision.accept is True
    assert prose_decision.confidence == pytest.approx(0.82)
    assert prose_decision.reasons == [REASON_TRUNCATED]

    json_req = _make_req(
        "req-trunc-json",
        "Return a valid JSON object.",
        metadata={"response_format": "json"},
    )
    json_analysis = _make_analysis(TaskClass.EXTRACT)
    truncated_json = ProviderResult(
        model_id="stub",
        text='{"status": "ok"}',
        finish_reason="length",
    )

    json_decision = await gate.gate(json_req, json_analysis, truncated_json, 0.82)
    assert json_decision.accept is False
    assert json_decision.confidence == pytest.approx(0.3)
    assert json_decision.reasons == [REASON_TRUNCATED]


@pytest.mark.asyncio
async def test_repetition_check_blocks() -> None:
    """REPETITION blocks when the repeated 4-gram ratio exceeds 0.5."""
    gate = SyncGate()
    req = _make_req("req-repeat", "Describe the ocean waves.")
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    repeated_text = " ".join(["the blue ocean waves"] * 12)
    result = ProviderResult(model_id="stub", text=repeated_text)

    decision = await gate.gate(req, analysis, result, q_hat=0.85)

    assert decision.accept is False
    assert decision.confidence == pytest.approx(0.3)
    assert REASON_REPETITION in decision.reasons


@pytest.mark.asyncio
async def test_lang_mismatch_standard_vs_quality_and_translation() -> None:
    """LANG_MISMATCH is flag-only in balanced, blocking in quality, skipped for translation."""
    gate = SyncGate()
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    en_prompt = "What are the main causes of ocean tides on Earth?"
    fr_output = "Les marées océaniques sont causées par la gravité de la Lune et du Soleil."
    result = ProviderResult(model_id="stub", text=fr_output)

    standard_req = _make_req(
        "req-lang-std",
        en_prompt,
        profile=PolicyProfile.BALANCED,
    )
    std_decision = await gate.gate(standard_req, analysis, result, q_hat=0.84)
    assert std_decision.accept is True
    assert std_decision.confidence == pytest.approx(0.84)
    assert REASON_LANG_MISMATCH in std_decision.reasons

    quality_req = _make_req(
        "req-lang-qual",
        en_prompt,
        profile=PolicyProfile.QUALITY,
    )
    qual_decision = await gate.gate(quality_req, analysis, result, q_hat=0.84)
    assert qual_decision.accept is False
    assert qual_decision.confidence == pytest.approx(0.3)
    assert REASON_LANG_MISMATCH in qual_decision.reasons

    # Script mismatch (Latin prompt -> Cyrillic output) also triggers LANG_MISMATCH.
    ru_result = ProviderResult(
        model_id="stub",
        text="Приливы возникают из-за гравитационного притяжения Луны и Солнца.",
    )
    script_decision = await gate.gate(quality_req, analysis, ru_result, q_hat=0.84)
    assert script_decision.accept is False
    assert REASON_LANG_MISMATCH in script_decision.reasons

    # Translation tasks must never trigger LANG_MISMATCH.
    trans_analysis = _make_analysis(TaskClass.REWRITE, intent="translation")
    trans_decision = await gate.gate(quality_req, trans_analysis, result, q_hat=0.84)
    assert trans_decision.accept is True
    assert REASON_LANG_MISMATCH not in trans_decision.reasons


@pytest.mark.asyncio
async def test_too_short_is_flag_only_for_target_tasks() -> None:
    """TOO_SHORT flags outputs < 10% expected length without blocking."""
    gate = SyncGate()
    req = _make_req(
        "req-short",
        "Summarize this architecture document: " + ("context " * 120),
    )
    analysis = _make_analysis(TaskClass.SUMMARIZE, est_output_tokens=128)
    result = ProviderResult(model_id="stub", text="Too brief.")

    decision = await gate.gate(req, analysis, result, q_hat=0.79)

    assert decision.accept is True
    assert decision.confidence == pytest.approx(0.79)
    assert decision.reasons == [REASON_TOO_SHORT]


@pytest.mark.asyncio
async def test_tool_ungrounded_calculator_and_kb_citations() -> None:
    """TOOL_UNGROUNDED blocks when calculator result or KB source IDs are missing."""
    gate = SyncGate()
    analysis = _make_analysis(TaskClass.MATH)

    calc_req = _make_req(
        "req-calc",
        "What is 18 * 24?",
        metadata={"calculator_result": 432},
    )
    wrong_calc = ProviderResult(model_id="stub", text="The total equals 430.")
    calc_fail = await gate.gate(calc_req, analysis, wrong_calc, q_hat=0.9)
    assert calc_fail.accept is False
    assert REASON_TOOL_UNGROUNDED in calc_fail.reasons

    kb_req = _make_req(
        "req-kb",
        "Cite the retention policy.",
        metadata={"kb_source_ids": ["KB-101", "KB-204"]},
    )
    uncited = ProviderResult(
        model_id="stub",
        text="Data is retained for thirty days under standard policy.",
    )
    kb_fail = await gate.gate(kb_req, analysis, uncited, q_hat=0.9)
    assert kb_fail.accept is False
    assert REASON_TOOL_UNGROUNDED in kb_fail.reasons

    grounded_req = _make_req(
        "req-grounded",
        "Compute total and cite policy.",
        metadata={"calculator_result": 432, "kb_source_ids": ["KB-101"]},
    )
    grounded_res = ProviderResult(
        model_id="stub",
        text="The calculated total is 432 according to KB-101.",
    )
    grounded_ok = await gate.gate(grounded_req, analysis, grounded_res, q_hat=0.9)
    assert grounded_ok.accept is True
    assert grounded_ok.reasons == []


@pytest.mark.asyncio
async def test_low_conf_verify_conditions_and_blocking() -> None:
    """LOW_CONF_VERIFY runs only under gating conditions and blocks when False."""
    failing_verifier = AsyncMock(return_value=False)
    gate = SyncGate(verifier=failing_verifier)

    req = _make_req(
        "req-verify",
        "Prove that the square root of 2 is irrational.",
        profile=PolicyProfile.BALANCED,
    )
    analysis = _make_analysis(TaskClass.MATH)
    result = ProviderResult(
        model_id="stub",
        text="Assume sqrt(2) = a/b in lowest terms, then both a and b are even.",
    )

    blocked = await gate.gate(req, analysis, result, q_hat=0.65)
    failing_verifier.assert_awaited_once()
    assert blocked.accept is False
    assert blocked.confidence == pytest.approx(0.3)
    assert blocked.reasons == [REASON_LOW_CONF_VERIFY]

    # Economy profile bypasses verifier.
    econ_verifier = AsyncMock(return_value=False)
    econ_gate = SyncGate(verifier=econ_verifier)
    econ_req = _make_req(
        "req-econ",
        "Solve 2+2.",
        profile=PolicyProfile.ECONOMY,
    )
    econ_ok = await econ_gate.gate(econ_req, analysis, result, q_hat=0.65)
    econ_verifier.assert_not_awaited()
    assert econ_ok.accept is True

    # q_hat >= 0.8 bypasses verifier.
    high_conf_ok = await econ_gate.gate(req, analysis, result, q_hat=0.85)
    econ_verifier.assert_not_awaited()
    assert high_conf_ok.accept is True

    # Passing verifier accepts.
    passing_verifier = AsyncMock(return_value=True)
    passing_gate = SyncGate(verifier=passing_verifier)
    passed = await passing_gate.gate(req, analysis, result, q_hat=0.65)
    passing_verifier.assert_awaited_once()
    assert passed.accept is True
    assert passed.confidence == pytest.approx(0.65)


@pytest.mark.asyncio
async def test_sync_gate_executes_under_5ms() -> None:
    """Deterministic checks complete well under 5 ms on a realistic response."""
    gate = SyncGate()
    req = _make_req(
        "req-perf",
        "Summarize the key principles of reliable distributed systems. " * 15,
        profile=PolicyProfile.QUALITY,
        metadata={"kb_source_ids": ["DOC-1"]},
    )
    analysis = _make_analysis(TaskClass.PLANNING_DESIGN)
    unique_sentences = [
        f"Component {i} handles fault isolation and retries independently." for i in range(30)
    ]
    result = ProviderResult(
        model_id="stub-perf",
        text="Based on DOC-1: " + " ".join(unique_sentences),
        finish_reason="stop",
    )

    # Warm up once, then measure mean execution time over multiple runs.
    await gate.gate(req, analysis, result, q_hat=0.9)

    start = time.perf_counter()
    iterations = 10
    for _ in range(iterations):
        decision = await gate.gate(req, analysis, result, q_hat=0.9)
        assert decision.accept is True
    elapsed_ms = ((time.perf_counter() - start) / iterations) * 1000.0

    assert elapsed_ms < 5.0


@pytest.mark.asyncio
async def test_sync_gate_never_logs_prompt_or_response_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log output contains IDs and codes only, never raw prompt or response text."""
    sentinel_prompt = "UNIQUE_PROMPT_SENTINEL_XYZ_123"
    sentinel_response = "UNIQUE_RESPONSE_SENTINEL_ABC_987"
    gate = SyncGate()
    req = _make_req("req-nolog", sentinel_prompt)
    analysis = _make_analysis(TaskClass.QA_SIMPLE)
    result = ProviderResult(model_id="stub-nolog", text=sentinel_response)

    with caplog.at_level(logging.DEBUG, logger="routellm.evaluation.sync_gate"):
        await gate.gate(req, analysis, result, q_hat=0.85)

    assert sentinel_prompt not in caplog.text
    assert sentinel_response not in caplog.text
    assert "req-nolog" in caplog.text
    assert "stub-nolog" in caplog.text
