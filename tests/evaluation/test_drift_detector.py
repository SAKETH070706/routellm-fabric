"""Unit and worker-integration tests for EWMADriftDetector."""

from __future__ import annotations

import logging

import pytest

from routellm.evaluation.capability_store import (
    BetaCapabilityStore,
    InMemoryBackend,
    InMemoryCache,
)
from routellm.evaluation.drift_detector import DriftState, EWMADriftDetector
from routellm.worker.eval_worker import evaluate_response_job


@pytest.mark.asyncio
async def test_healthy_stream_tolerates_occasional_failure() -> None:
    """A healthy stream stays non-degraded despite a single isolated failure."""
    store = BetaCapabilityStore(backend=InMemoryBackend(), cache=InMemoryCache())
    detector = EWMADriftDetector(
        capability_store=store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=10,
        default_baseline=0.85,
    )

    for _ in range(10):
        state = await detector.observe("gpt-4o-mini", "math", success=True)
        assert state.degraded is False

    # One isolated failure moves EWMA slightly, staying well above alarm threshold.
    after_blip = await detector.observe("gpt-4o-mini", "math", success=False)
    assert after_blip.degraded is False
    assert await store.is_degraded("gpt-4o-mini", "math") is False

    for _ in range(5):
        state = await detector.observe("gpt-4o-mini", "math", success=True)
        assert state.degraded is False


@pytest.mark.asyncio
async def test_min_samples_guard_prevents_premature_alarm() -> None:
    """Early failures before min_samples must not flip degraded=True prematurely."""
    store = BetaCapabilityStore(backend=InMemoryBackend(), cache=InMemoryCache())
    detector = EWMADriftDetector(
        capability_store=store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=10,
        default_baseline=0.85,
    )

    for idx in range(9):
        state = await detector.observe("m-cold", "code", success=False)
        assert state.n_samples == idx + 1
        assert state.degraded is False
        assert await store.is_degraded("m-cold", "code") is False

    # On the 10th observation (n_samples == min_samples), alarm trips.
    tenth = await detector.observe("m-cold", "code", success=False)
    assert tenth.n_samples == 10
    assert tenth.degraded is True
    assert await store.is_degraded("m-cold", "code") is True


@pytest.mark.asyncio
async def test_sudden_quality_drop_trips_alarm_and_updates_store() -> None:
    """Sustained failures after warmup trip degraded=True in both detector and store."""
    store = BetaCapabilityStore(backend=InMemoryBackend(), cache=InMemoryCache())
    detector = EWMADriftDetector(
        capability_store=store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=10,
        default_baseline=0.85,
    )

    assert detector.get_state("m-drop", "reasoning") is None

    for _ in range(10):
        await detector.observe("m-drop", "reasoning", success=True)

    # Consecutive failures cause EWMA to fall >= 0.15 below baseline (0.85 -> <= 0.70).
    for _ in range(3):
        state = await detector.observe("m-drop", "reasoning", success=False)

    assert state.degraded is True
    assert state.baseline - state.ewma >= 0.15
    assert await store.is_degraded("m-drop", "reasoning") is True

    # get_state returns a defensive copy.
    snapshot = detector.get_state("m-drop", "reasoning")
    assert isinstance(snapshot, DriftState)
    snapshot.degraded = False
    latest = detector.get_state("m-drop", "reasoning")
    assert latest is not None
    assert latest.degraded is True


@pytest.mark.asyncio
async def test_hysteresis_and_auto_recovery() -> None:
    """Degraded stays True in the hysteresis band and clears once within recovery_threshold."""
    store = BetaCapabilityStore(backend=InMemoryBackend(), cache=InMemoryCache())
    detector = EWMADriftDetector(
        capability_store=store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=5,
        default_baseline=0.85,
    )

    for _ in range(5):
        state = await detector.observe("m-rec", "extraction", success=False)
    assert state.degraded is True
    assert await store.is_degraded("m-rec", "extraction") is True

    # Feed successes until gap enters the hysteresis zone (0.05 < gap < 0.15).
    saw_hysteresis_hold = False
    for _ in range(25):
        state = await detector.observe("m-rec", "extraction", success=True)
        gap = state.baseline - state.ewma
        if 0.05 < gap < 0.15:
            assert state.degraded is True
            assert await store.is_degraded("m-rec", "extraction") is True
            saw_hysteresis_hold = True
        if not state.degraded:
            break

    assert saw_hysteresis_hold is True
    assert state.degraded is False
    assert state.baseline - state.ewma <= 0.05
    assert await store.is_degraded("m-rec", "extraction") is False


@pytest.mark.asyncio
async def test_worker_integration_trips_and_recovers_degraded_flag(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """evaluate_response_job updates BetaCapabilityStore and EWMADriftDetector end-to-end."""
    store = BetaCapabilityStore(
        backend=InMemoryBackend(),
        cache=InMemoryCache(),
        prior_overrides={("worker-model", "math", "word"): (9.0, 1.0)},
        decay=0.995,
    )
    detector = EWMADriftDetector(
        capability_store=store,
        alpha=0.2,
        drop_threshold=0.15,
        recovery_threshold=0.05,
        min_samples=5,
        default_baseline=0.85,
    )
    ctx = {"capability_store": store, "drift_detector": detector}

    sentinel_prompt = "SENTINEL_DRIFT_PROMPT_999"
    sentinel_bad = "SENTINEL_DRIFT_BAD_RESPONSE_888 #### 0"
    sentinel_good = "SENTINEL_DRIFT_GOOD_RESPONSE_777 #### 42"

    with caplog.at_level(logging.DEBUG):
        # 1. Warmup with 5 passing jobs -> healthy.
        for idx in range(5):
            res = await evaluate_response_job(
                ctx,
                {
                    "request_id": f"warm-{idx}",
                    "model_id": "worker-model",
                    "task_class": "math",
                    "bucket": "word",
                    "prompt": sentinel_prompt,
                    "response_text": sentinel_good,
                    "expected_answer": "42",
                },
            )
            assert res["passed"] is True
        assert await store.is_degraded("worker-model", "math") is False

        # 2. Sudden outage (5 failing jobs) -> trips degraded=True in store & detector.
        for idx in range(5):
            res = await evaluate_response_job(
                ctx,
                {
                    "request_id": f"fail-{idx}",
                    "model_id": "worker-model",
                    "task_class": "math",
                    "bucket": "word",
                    "prompt": sentinel_prompt,
                    "response_text": sentinel_bad,
                    "expected_answer": "42",
                },
            )
            assert res["passed"] is False

        assert await store.is_degraded("worker-model", "math") is True
        degraded_state = detector.get_state("worker-model", "math")
        assert degraded_state is not None
        assert degraded_state.degraded is True

        # 3. Recovery stream -> clears degraded=False in store & detector.
        for idx in range(15):
            await evaluate_response_job(
                ctx,
                {
                    "request_id": f"recover-{idx}",
                    "model_id": "worker-model",
                    "task_class": "math",
                    "bucket": "word",
                    "prompt": sentinel_prompt,
                    "response_text": sentinel_good,
                    "expected_answer": "42",
                },
            )
            if not await store.is_degraded("worker-model", "math"):
                break

        assert await store.is_degraded("worker-model", "math") is False
        recovered_state = detector.get_state("worker-model", "math")
        assert recovered_state is not None
        assert recovered_state.degraded is False

    for forbidden in (sentinel_prompt, sentinel_bad, sentinel_good):
        assert forbidden not in caplog.text
    assert "worker-model" in caplog.text
