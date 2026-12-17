"""Tests for M3 PII detection (Verhoeff, Luhn, regex, optional NLP) and redaction."""

from __future__ import annotations

import builtins
import logging
from typing import Any

import pytest

from routellm.analyzer.engine import RequestAnalyzer
from routellm.analyzer.privacy import (
    PiiDetector,
    PrivacyRedactor,
    luhn_check,
    verhoeff_check,
)
from routellm.contracts.models import Message, PrivacyClass, RouteRequest


def test_verhoeff_and_luhn_validators() -> None:
    # Known valid Verhoeff 12-digit numbers (first digit >= 2)
    assert verhoeff_check("234123412347") is False
    # Generate valid Verhoeff check digit check via round-trip property:
    from routellm.analyzer.privacy import _VERHOEFF_D, _VERHOEFF_P

    # Build a valid 12-digit Aadhaar-like number dynamically using Verhoeff inverse
    inv = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)
    prefix = "49911866524"
    c = 0
    for idx, ch in enumerate(reversed(prefix)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[(idx + 1) % 8][int(ch)]]
    valid_aadhaar = prefix + str(inv[c])
    assert verhoeff_check(valid_aadhaar) is True
    # Flipping last digit invalidates Verhoeff checksum
    bad_aadhaar = prefix + str((int(valid_aadhaar[-1]) + 1) % 10)
    assert verhoeff_check(bad_aadhaar) is False

    # Luhn test (standard test card numbers)
    assert luhn_check("4532 0151 1283 0366") is True
    assert luhn_check("4532 0151 1283 0367") is False


def test_pii_categories_and_redaction_roundtrip() -> None:
    detector = PiiDetector(enable_spacy=False, enable_presidio=False)
    redactor = PrivacyRedactor(detector)

    text = (
        "Contact rahul@example.com or +91 9876543210, "
        "UPI rahul@okicici, IP 192.168.1.45, PAN ABCDE1234F, "
        "IFSC HDFC0001234, Card 4532-0151-1283-0366, "
        "Key sk-test1234567890abcdef1234."
    )
    privacy, spans, categories = detector.detect(text)
    assert privacy == PrivacyClass.RESTRICTED
    for expected in (
        "EMAIL",
        "INDIAN_MOBILE",
        "UPI_ID",
        "IP_ADDRESS",
        "PAN",
        "IFSC",
        "CREDIT_CARD",
        "API_KEY",
    ):
        assert expected in categories

    # Spans carry offsets only, never raw PII text
    for sp in spans:
        assert sp.end > sp.start

    redacted, mapping = redactor.redact(text)
    assert "rahul@example.com" not in redacted
    assert "9876543210" not in redacted
    assert "ABCDE1234F" not in redacted
    assert "4532-0151-1283-0366" not in redacted
    assert "sk-test1234567890abcdef1234" not in redacted
    assert "<EMAIL_1>" in redacted
    assert "<PAN_1>" in redacted

    restored = redactor.restore("Confirmed for <EMAIL_1> and <PAN_1>.", mapping)
    assert "rahul@example.com" in restored
    assert "ABCDE1234F" in restored


def test_privacy_suite_precision_and_recall() -> None:
    """Validate >= 0.95 precision and >= 0.90 recall across 60+ labelled strings."""
    from routellm.analyzer.privacy import _VERHOEFF_D, _VERHOEFF_P

    inv = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)

    def make_aadhaar(base11: str) -> str:
        c = 0
        for idx, ch in enumerate(reversed(base11)):
            c = _VERHOEFF_D[c][_VERHOEFF_P[(idx + 1) % 8][int(ch)]]
        return base11 + str(inv[c])

    detector = PiiDetector(enable_spacy=False, enable_presidio=False)

    positives: list[tuple[str, PrivacyClass]] = []
    for i in range(15):
        positives.append((f"user{i}@company{i}.org", PrivacyClass.SENSITIVE))
    for i in range(15):
        positives.append((f"My mobile is +91 98765000{i:02d}", PrivacyClass.SENSITIVE))
    for i in range(15):
        aad = make_aadhaar(f"499118665{i:02d}")
        positives.append((f"ID is {aad[:4]} {aad[4:8]} {aad[8:]}", PrivacyClass.RESTRICTED))
    for i in range(15):
        positives.append((f"PAN ABCDE12{i:02d}F and IFSC SBIN000{i:04d}", PrivacyClass.RESTRICTED))

    negatives: list[str] = [
        "Explain Python decorators.",
        "Order ID 1234567890123 is invalid checksum.",
        "Calculate 2024 * 12 + 99.",
        "Version 10.20.300.400 is not a valid IP.",
        "Summarize microservices patterns.",
        "How does cosine similarity work?",
        "Write a unit test for binary search.",
        "What is the capital of France?",
        "Compare Redis and PostgreSQL.",
        "Reference code 987654321 is just a ticket number.",
    ]

    tp = 0
    fn = 0
    for text, expected_cls in positives:
        priv, spans, _ = detector.detect(text)
        if priv == expected_cls and spans:
            tp += 1
        else:
            fn += 1

    fp = 0
    for text in negatives:
        priv, spans, _ = detector.detect(text)
        if priv != PrivacyClass.PUBLIC or spans:
            fp += 1

    precision = tp / (tp + fp)
    recall = tp / (tp + fn)
    assert precision >= 0.95, f"Precision too low: {precision:.3f}"
    assert recall >= 0.90, f"Recall too low: {recall:.3f}"


def test_optional_spacy_and_presidio_failure_graceful(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("spacy", "presidio_analyzer"):
            raise ImportError(f"Simulated missing {name}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    detector = PiiDetector(enable_spacy=True, enable_presidio=True)
    assert detector.spacy_available is False
    assert detector.presidio_available is False

    priv, _, cats = detector.detect("Email me at dev@example.com")
    assert priv == PrivacyClass.SENSITIVE
    assert "EMAIL" in cats


@pytest.mark.asyncio
async def test_no_raw_pii_in_analysis_or_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    analyzer = RequestAnalyzer()
    secret_email = "topsecret.person@hidden-domain.com"
    req = RouteRequest(
        request_id="req_pii_log",
        tenant_id="t1",
        messages=[Message(role="user", content=f"Send report to {secret_email}")],
    )
    detailed = await analyzer.analyze_detailed(req)
    assert secret_email not in detailed.privacy.redacted_prompt
    assert secret_email not in detailed.normalized_prompt
    assert secret_email not in caplog.text
