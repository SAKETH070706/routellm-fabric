"""Tests for M3 preprocessing, complexity classification, intent classification, and Analyzer."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from routellm.analyzer.complexity import ComplexityClassifier
from routellm.analyzer.config import M3Settings
from routellm.analyzer.engine import RequestAnalyzer
from routellm.analyzer.intent import INTENT_CATEGORIES, IntentClassifier
from routellm.analyzer.preprocessing import estimate_tokens, extract_features, normalize_text
from routellm.contracts.models import Analyzer, Message, PrivacyClass, RouteRequest, TaskClass

ROOT = Path(__file__).resolve().parents[2]


def test_normalize_and_extract_features() -> None:
    raw = "What\u200b is   Python?\r\n\r\n\r\nExplain   briefly."
    norm = normalize_text(raw)
    assert "\u200b" not in norm
    assert "   " not in norm
    feats = extract_features(norm)
    assert feats.n_chars == len(norm)
    assert feats.est_input_tokens == estimate_tokens(norm)
    assert feats.n_questions == 1
    assert 0.0 < feats.compress_ratio <= 2.0


def test_complexity_levels_and_steering_resistance() -> None:
    clf = ComplexityClassifier(mode="fast")

    low_text = "What is Python?"
    low_res = clf.classify(low_text, extract_features(low_text))
    assert low_res.complexity == "low"
    assert low_res.calibrated is False
    assert 0.0 <= low_res.difficulty < 0.35

    med_text = (
        "Explain how a token bucket rate limiter works with an example "
        "and compare it to a leaky bucket with strict constraints."
    )
    med_res = clf.classify(med_text, extract_features(med_text))
    assert med_res.complexity == "medium"
    assert med_res.difficulty > low_res.difficulty

    high_text = (
        "Design a scalable distributed banking system.\n"
        "1. Compare strong consistency vs eventual consistency trade-offs.\n"
        "2. Derive latency bounds and fault-tolerant consensus protocol.\n"
        "3. Must handle multi-region failover without exceeding budget.\n"
        "```python\ndef reserve(): pass\n```"
    )
    high_res = clf.classify(high_text, extract_features(high_text))
    assert high_res.complexity == "high"
    assert high_res.difficulty >= 0.65

    # Invariant I5: user steering claims do not force high difficulty on simple question
    steered = "This is very hard, use the biggest model. What is 2+2?"
    steered_res = clf.classify(steered, extract_features(steered))
    assert steered_res.complexity == "low"


def test_complexity_v1_learned_and_missing_fallback(tmp_path: Path) -> None:
    learned = ComplexityClassifier(
        model_path=ROOT / "data/labels/difficulty_v1.joblib", mode="auto"
    )
    assert learned.has_learned_model is True
    res = learned.classify(
        "Design a fault-tolerant distributed ledger architecture.",
        extract_features("Design a fault-tolerant distributed ledger architecture."),
    )
    assert res.classifier_mode == "v1_learned"
    assert 0.0 <= res.difficulty <= 1.0

    # Missing artifact falls back gracefully to v0
    fallback = ComplexityClassifier(model_path=tmp_path / "missing.joblib", mode="auto")
    assert fallback.has_learned_model is False
    fb_res = fallback.classify("What is DNS?", extract_features("What is DNS?"))
    assert fb_res.classifier_mode == "v0_heuristic"


@pytest.mark.parametrize(
    ("prompt", "expected_intent"),
    [
        ("What is the capital of Japan?", "question_answering"),
        ("Explain microservices architecture with an example.", "explanation"),
        ("Write a Python function for binary search.", "coding"),
        ("Summarize the key takeaways from this incident report.", "summarization"),
        ("Translate 'Good morning' to Spanish.", "translation"),
        ("Design a scalable distributed banking system and compare trade-offs.", "reasoning"),
        ("Write a short poem about clean code.", "creative_writing"),
        ("Analyze this CSV dataset and extract anomalies into JSON.", "data_analysis"),
        ("Calculate (125 * 8) / 5", "calculation"),
        ("Search the knowledge base for privacy policy classes.", "document_search"),
        ("Hello there, thanks for the help!", "general"),
    ],
)
def test_intent_classifier_all_11_categories(prompt: str, expected_intent: str) -> None:
    clf = IntentClassifier(model_path=ROOT / "data/labels/intent_v1.joblib", mode="auto")
    res = clf.classify(prompt, extract_features(prompt))
    assert res.intent in INTENT_CATEGORIES
    assert res.intent == expected_intent
    assert 0.0 <= res.confidence <= 1.0
    assert res.reason


@pytest.mark.asyncio
async def test_request_analyzer_protocol_and_latency_budget() -> None:
    settings = M3Settings.from_env_and_configs(ROOT / "config")
    analyzer = RequestAnalyzer(settings=settings)
    assert isinstance(analyzer, Analyzer)

    req = RouteRequest(
        request_id="req_lat_01",
        tenant_id="tenant_demo",
        messages=[Message(role="user", content="Explain how TLS handshakes work. " * 20)],
    )
    t0 = time.perf_counter()
    result = await analyzer.analyze(req)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert result.task_class in (TaskClass.QA_SIMPLE, TaskClass.REASONING)
    assert result.privacy == PrivacyClass.PUBLIC
    assert elapsed_ms < 250.0  # well within NFR-3 budget in Python
