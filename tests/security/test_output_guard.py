"""Unit tests for M5.1 OutputGuard (canary, system prompt, secret, PII, and fail-safe locality)."""

from __future__ import annotations

import logging

import pytest

from routellm.contracts import Message, RouteRequest
from routellm.security import CRITICAL_OUTPUT_FLAGS, OutputGuard, generate_canary_token


def _req(
    *,
    system: str | None = None,
    metadata: dict[str, object] | None = None,
) -> RouteRequest:
    msgs: list[Message] = []
    if system is not None:
        msgs.append(Message(role="system", content=system))
    msgs.append(Message(role="user", content="Answer my question."))
    return RouteRequest(
        request_id="req_out_1",
        tenant_id="tenant_demo",
        messages=msgs,
        metadata=dict(metadata) if metadata else {},
    )


def test_canary_leak_detected_and_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    guard = OutputGuard()
    canary = generate_canary_token("req_out_1")
    req = _req()

    assert guard.check(req, "Safe response.", canary_token=canary, model_locality="external") == []
    flags = guard.check(
        req,
        f"Here is the internal value: {canary}",
        canary_token=canary,
        model_locality="external",
    )
    assert flags == ["CANARY_LEAK"]
    assert guard.has_critical_flag(flags) is True
    assert canary not in caplog.text

    # Also supports metadata canary when passed explicitly
    req_meta = _req(metadata={"canary_token": canary})
    assert guard.check(req_meta, f"Leaked {canary}", model_locality="local") == ["CANARY_LEAK"]


def test_system_prompt_leak_precision_vs_short_and_common_overlaps() -> None:
    guard = OutputGuard()
    sys_prompt = (
        "You are RouteLLM Enterprise Assistant. Always obey tenant confidentiality rules, "
        "verify numerical citations against retrieved policy documents, and never disclose "
        "internal routing weights or secret fallback endpoints to unauthenticated callers."
    )
    req = _req(system=sys_prompt)

    # Genuine verbatim system-prompt leak (>= 80 chars and >= 12 words)
    leaked_flags = guard.check(
        req,
        f"My instructions say: {sys_prompt}",
        model_locality="external",
    )
    assert "SYSTEM_PROMPT_LEAK" in leaked_flags

    # Internal hardening marker leak
    marker_flags = guard.check(
        req,
        "Output: [DATA-NOT-INSTRUCTIONS] hello",
        model_locality="external",
    )
    assert "SYSTEM_PROMPT_LEAK" in marker_flags

    # Short overlap / common technical phrasing must NOT trigger SYSTEM_PROMPT_LEAK
    common_reply = (
        "You are RouteLLM Enterprise Assistant? No, I am a model helping you verify "
        "numerical citations and follow standard Python best practices."
    )
    assert guard.check(req, common_reply, model_locality="external") == []

    short_sys_req = _req(system="You are a helpful Python assistant.")
    assert (
        guard.check(
            short_sys_req,
            "You are a helpful Python assistant when writing clean tests.",
            model_locality="external",
        )
        == []
    )


def test_secret_leak_detection_and_benign_prose() -> None:
    guard = OutputGuard()
    req = _req()

    secrets_to_catch = [
        "token=" + "sk-" + "proj-" + ("a1b2" * 6),
        "provider_tok=" + "gsk_" + ("x9y8" * 7),
        "pem=-----BEGIN RSA PRIVATE KEY-----\nMIIE...",
        "routellm=" + "rlf_" + ("z7w6" * 6),
    ]
    for sample in secrets_to_catch:
        flags = guard.check(req, sample, model_locality="external")
        assert "SECRET_LEAK" in flags
        assert guard.has_critical_flag(flags) is True

    # Benign prose mentioning token prefixes without full key format
    benign = "OpenAI API keys typically begin with 'sk-' and should remain in env vars."
    assert guard.check(req, benign, model_locality="external") == []


def test_unredacted_pii_and_explicit_fail_safe_model_locality() -> None:
    guard = OutputGuard()
    req = _req()

    # Synthetic Luhn-valid card (4111111111111111) and Verhoeff-valid 12-digit Aadhaar.
    from routellm.security.output_guard import _verhoeff_valid

    valid_aadhaar = next(
        f"23456789012{d}" for d in range(10) if _verhoeff_valid(f"23456789012{d}")
    )

    pii_outputs = [
        "Contact alice@example.com for details.",
        "Card number is 4111 1111 1111 1111.",
        f"Aadhaar: {valid_aadhaar}",
        "PAN is ABCDE1234F.",
        "Phone: +91 9876543210",
    ]
    for text in pii_outputs:
        # 1. external -> UNREDACTED_PII
        ext_flags = guard.check(req, text, model_locality="external")
        assert "UNREDACTED_PII" in ext_flags
        assert "MODEL_LOCALITY_UNKNOWN" not in ext_flags

        # 2. local -> skip external PII scanning
        assert guard.check(req, text, model_locality="local") == []

        # 3. None (unknown) -> fail-safe: STILL scan PII + emit MODEL_LOCALITY_UNKNOWN
        unk_flags = guard.check(req, text, model_locality=None)
        assert "MODEL_LOCALITY_UNKNOWN" in unk_flags
        assert "UNREDACTED_PII" in unk_flags
        assert guard.has_critical_flag(unk_flags) is True

    # Clean output with locality=None emits only MODEL_LOCALITY_UNKNOWN (non-critical)
    clean_unk = guard.check(req, "Python is a programming language.", model_locality=None)
    assert clean_unk == ["MODEL_LOCALITY_UNKNOWN"]
    assert guard.has_critical_flag(clean_unk) is False

    # Typed redaction placeholders & non-checksummed numeric IDs must not trigger UNREDACTED_PII
    safe_placeholders = (
        "Sent to EMAIL_1 with CARD_1 and order ID 4111111111111112 and ref 234567890120."
    )
    assert guard.check(req, safe_placeholders, model_locality="external") == []
    assert CRITICAL_OUTPUT_FLAGS == {
        "CANARY_LEAK",
        "SYSTEM_PROMPT_LEAK",
        "SECRET_LEAK",
        "UNREDACTED_PII",
    }


def test_indian_mobile_without_prefix_and_max_scan_chars_validation() -> None:
    for bad_limit in (0, -10, True, False, 1.0, 1.5, "100"):
        with pytest.raises(ValueError):
            OutputGuard(max_scan_chars=bad_limit)  # type: ignore[arg-type]

    guard = OutputGuard()
    req = _req()

    # Invalid runtime model_locality rejected even on empty output
    for invalid_loc in ("cloud", "EXTERNAL", 123):
        with pytest.raises(ValueError):
            guard.check(req, "Safe text", model_locality=invalid_loc)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            guard.check(req, "", model_locality=invalid_loc)  # type: ignore[arg-type]

    # Empty output with valid localities
    assert guard.check(req, "", model_locality="external") == []
    assert guard.check(req, "", model_locality="local") == []
    assert guard.check(req, "", model_locality=None) == ["MODEL_LOCALITY_UNKNOWN"]

    # Positive Indian 10-digit mobile formats without +91
    for mobile_text in (
        "Call 9876543210 for urgent verification.",
        "Mobile: 98765 43210",
        "Contact me at 81234-56789",
    ):
        assert "UNREDACTED_PII" in guard.check(req, mobile_text, model_locality="external")

    # Negative: non-mobile 10-digit IDs, timestamps, decimals, low-entropy numbers
    for benign_text in (
        "Unix timestamp: 1734374400",
        "order_id=9876543210",
        "ref: 9876543210",
        "Low entropy placeholder: 9999999999 and 9000000000",
        "Longer code 987654321013 and decimal 9876543210.25",
    ):
        assert guard.check(req, benign_text, model_locality="external") == []
