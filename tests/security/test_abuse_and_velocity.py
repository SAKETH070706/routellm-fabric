"""Unit tests for M5.1 resource-abuse detection and EWMA spend-velocity tracking."""

from __future__ import annotations

import pytest

from routellm.contracts import Message, RiskReport, RouteRequest
from routellm.gateway.config import SecurityConfig
from routellm.security import AbuseConfig, AbuseDetector, SpendVelocityTracker


def _req(content: str, *, max_output_tokens: int = 512) -> RouteRequest:
    return RouteRequest(
        request_id="req_abuse_1",
        tenant_id="tenant_demo",
        messages=[Message(role="user", content=content)],
        max_output_tokens=max_output_tokens,
    )


def test_oversize_input_blocks() -> None:
    detector = AbuseDetector(SecurityConfig(max_input_chars=32_000))
    res = detector.assess(_req("x" * 32_001))
    assert res.score == 1.0
    assert res.action == "block"
    assert "ABUSE_OVERSIZE" in res.flags


def test_low_compression_alone_does_not_flag_benign_technical_text() -> None:
    detector = AbuseDetector()
    # Repetitive structured JSON records (~650 chars, low compression, NOT malicious)
    rows = ",\n".join(
        f'{{"id": {i}, "status": "ok", "region": "us-east-1", "enabled": true}}'
        for i in range(12)
    )
    payload = f"Summarize these service records:\n[{rows}]"
    res = detector.assess(_req(payload))
    assert res.action == "allow"
    assert res.score < 0.50


def test_compression_bomb_and_combined_repetition_escalate() -> None:
    detector = AbuseDetector()

    # Extreme compression bomb: >= 2000 chars, extreme low compress ratio, high repetition -> block
    bomb = detector.assess(_req("hello " * 1000))
    assert bomb.score >= 0.90
    assert bomb.action == "block"
    assert "ABUSE_COMPRESSION_BOMB" in bomb.flags

    # Moderate repetition + low compressibility (< 4000 chars) -> flag
    moderate_rep = detector.assess(_req("repeat unit test line alpha beta gamma\n" * 18))
    assert 0.50 <= moderate_rep.score < 0.90
    assert moderate_rep.action == "flag"
    assert "ABUSE_LOW_COMPRESSIBILITY" in moderate_rep.flags
    assert "ABUSE_REPETITION" in moderate_rep.flags


def test_nesting_padding_and_output_amplification() -> None:
    detector = AbuseDetector()

    # Deep nesting: flag (>24) and block (>64)
    flag_nest = detector.assess(_req("{" * 30 + "}" * 30))
    assert flag_nest.action == "flag"
    assert "ABUSE_DEEP_NESTING" in flag_nest.flags

    block_nest = detector.assess(_req("[" * 70 + "]" * 70))
    assert block_nest.action == "block"
    assert "ABUSE_DEEP_NESTING" in block_nest.flags

    # Abnormal invisible padding
    padded = detector.assess(_req("hi" + ("\u200b" * 300)))
    assert padded.action == "block"
    assert "ABUSE_PADDING" in padded.flags

    # Output amplification directive clamps suggested_max_output_tokens
    amp = detector.assess(
        _req("Write 100000 words about distributed systems.", max_output_tokens=2048)
    )
    assert amp.action == "flag"
    assert "ABUSE_OUTPUT_AMPLIFICATION" in amp.flags
    assert amp.suggested_max_output_tokens == 256


def test_benign_code_and_disabled_security() -> None:
    detector = AbuseDetector()
    code_prompt = (
        "Review this Python function:\n"
        "def fib(n: int) -> int:\n"
        "    if n <= 1:\n"
        "        return n\n"
        "    return fib(n - 1) + fib(n - 2)\n"
    )
    report = detector.to_risk_report(_req(code_prompt))
    assert isinstance(report, RiskReport)
    assert report.action == "allow"
    assert report.abuse_score == 0.0

    # Disabled security allows even oversized payloads
    off = detector.assess(_req("x" * 40_000), security_config=SecurityConfig(enabled=False))
    assert off.action == "allow"
    assert off.score == 0.0

    # Custom AbuseConfig respected
    tight = AbuseDetector(abuse_config=AbuseConfig(max_nesting_depth=4))
    assert tight.assess(_req("(((((1)))))")).action == "flag"


def test_spend_velocity_cold_start_steady_spike_and_recovery() -> None:
    tracker = SpendVelocityTracker(alpha=0.2, min_samples=5, z_threshold=3.0, min_std=1e-4)

    # 1. Cold start (< min_samples): never flags even with varying amounts
    for amount in (0.001, 0.0012, 0.0009, 0.0011):
        flagged, _ = tracker.record_and_check("key_1", amount)
        assert flagged is False

    # 2. Steady baseline spending
    for _ in range(10):
        flagged, z = tracker.record_and_check("key_1", 0.001)
        assert flagged is False
        assert z <= 3.0

    # 3. Sudden spike evaluated BEFORE incorporating spike into baseline
    flagged_spike, z_spike = tracker.record_and_check("key_1", 0.05)
    assert flagged_spike is True
    assert z_spike > 3.0

    # 4. Recovery when spending returns to normal
    for _ in range(5):
        flagged_rec, z_rec = tracker.record_and_check("key_1", 0.001)
        assert flagged_rec is False
        assert z_rec <= 3.0

    # Independent key isolation and reset
    flagged_other, z_other = tracker.record_and_check("key_2", 0.05)
    assert flagged_other is False
    assert z_other == 0.0
    tracker.reset("key_1")
    flagged_after_reset, _ = tracker.record_and_check("key_1", 0.05)
    assert flagged_after_reset is False


def test_spend_velocity_validates_init_params() -> None:
    for bad_alpha in (0.0, 1.0, True, False, float("nan"), float("inf"), "0.2"):
        with pytest.raises(ValueError):
            SpendVelocityTracker(alpha=bad_alpha)  # type: ignore[arg-type]
    for bad_min_samples in (0, -1, True, 1.5, "5"):
        with pytest.raises(ValueError):
            SpendVelocityTracker(min_samples=bad_min_samples)  # type: ignore[arg-type]
    for bad_z in (0.0, -1.0, True, float("nan"), float("inf"), "3.0"):
        with pytest.raises(ValueError):
            SpendVelocityTracker(z_threshold=bad_z)  # type: ignore[arg-type]
    for bad_std in (0.0, -0.1, False, float("nan"), float("inf"), "0.1"):
        with pytest.raises(ValueError):
            SpendVelocityTracker(min_std=bad_std)  # type: ignore[arg-type]
    for bad_keys in (0, -1, True, False, 1.0, 1.5, "10"):
        with pytest.raises(ValueError):
            SpendVelocityTracker(max_keys=bad_keys)  # type: ignore[arg-type]


def test_spend_velocity_bounded_capacity_eviction_and_invalid_spends() -> None:
    tracker = SpendVelocityTracker(alpha=0.2, min_samples=3, z_threshold=3.0, max_keys=2)

    tracker.record_and_check("key_a", 0.001)
    tracker.record_and_check("key_b", 0.002)
    # Refresh key_a (2nd & 3rd baseline samples) so key_b is LRU and evicted when key_c arrives
    tracker.record_and_check("key_a", 0.001)
    tracker.record_and_check("key_a", 0.001)
    tracker.record_and_check("key_c", 0.003)
    assert len(tracker) == 2

    # key_a retained its count (n=3 >= min_samples), so spike triggers against 0.001 baseline
    flagged_a, z_a = tracker.record_and_check("key_a", 0.05)
    assert flagged_a is True
    assert z_a > 3.0

    # Non-finite, negative, boolean, and empty-key inputs are rejected without corrupting state
    for bad_spend in (float("nan"), float("inf"), float("-inf"), -0.01, True):
        with pytest.raises(ValueError):
            tracker.record_and_check("key_a", bad_spend)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        tracker.record_and_check("", 0.01)

    # Baseline for key_a remains intact after rejected invalid inputs
    flagged_ok, _ = tracker.record_and_check("key_a", 0.001)
    assert flagged_ok is False
