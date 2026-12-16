"""Unit and property tests for M1 PolicyRouter (invariants I1, I4, I5)."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from routellm.contracts import (
    AnalysisResult,
    ErrorCode,
    Features,
    Message,
    PolicyProfile,
    PrivacyClass,
    ProviderResult,
    Router,
    RouteRequest,
    TaskClass,
    TenantState,
)
from routellm.gateway.config import ConfigStore
from routellm.router import PolicyRouter
from routellm.stubs import StubCapabilityStore, StubExecutor

ROOT = Path(__file__).resolve().parents[2]


def _make_router() -> PolicyRouter:
    return PolicyRouter(
        config_store=ConfigStore(ROOT / "config"),
        capability_store=StubCapabilityStore(),
        executor=StubExecutor(),
    )


def _make_analysis(
    privacy: PrivacyClass = PrivacyClass.PUBLIC, difficulty: float = 0.2
) -> AnalysisResult:
    return AnalysisResult(
        features=Features(n_chars=20, est_input_tokens=10),
        difficulty=difficulty,
        task_class=TaskClass.QA_SIMPLE,
        intent="qa",
        privacy=privacy,
        pii_spans=[],
        needs_tools=[],
        est_output_tokens=64,
        analyzer_version="test-v1",
    )


def test_policy_router_implements_protocol() -> None:
    assert isinstance(_make_router(), Router)


@pytest.mark.asyncio
async def test_restricted_never_routed_to_external() -> None:
    router = _make_router()
    req = RouteRequest(
        request_id="req_priv_1",
        tenant_id="t1",
        messages=[Message(role="user", content="My Aadhaar is 1234 5678 9012")],
        deadline_ms=200,
    )
    tenant = TenantState(tenant_id="t1", remaining_usd=5.0, per_request_cap_usd=0.05)
    decision = await router.decide(req, _make_analysis(PrivacyClass.RESTRICTED), tenant)
    assert decision.chosen_model_id == "local-s"
    assert all(c.model_id == "local-s" for c in decision.ranked)


@pytest.mark.asyncio
async def test_budget_exhausted_returns_typed_error() -> None:
    router = _make_router()
    req = RouteRequest(
        request_id="req_bud_1",
        tenant_id="t1",
        messages=[Message(role="user", content="Hello")],
    )
    # Zero remaining budget blocks all paid models, leaving only local-s ($0)
    # Use RESTRICTED=False + local-s disabled? No, test with remaining_usd=-1.0
    tenant = TenantState(tenant_id="t1", remaining_usd=-1.0, per_request_cap_usd=0.05)
    decision = await router.decide(req, _make_analysis(PrivacyClass.PUBLIC), tenant)
    assert decision.chosen_model_id is None
    assert decision.error == ErrorCode.BUDGET_EXHAUSTED


@pytest.mark.asyncio
async def test_next_candidate_respects_max_hops_and_never_repeats() -> None:
    router = _make_router()
    req = RouteRequest(
        request_id="req_fb_1",
        tenant_id="t1",
        messages=[Message(role="user", content="Explain microservices")],
    )
    tenant = TenantState(tenant_id="t1", remaining_usd=5.0, per_request_cap_usd=0.05)
    decision = await router.decide(req, _make_analysis(), tenant)
    assert decision.chosen_model_id is not None

    failed = [ProviderResult(model_id=decision.chosen_model_id)]
    nxt = await router.next_candidate(decision, failed, "error", 5000, 0.05)
    assert nxt != decision.chosen_model_id

    # Exhaust max_hops (3)
    failed_3 = [
        ProviderResult(model_id="ext-small"),
        ProviderResult(model_id="ext-small-2"),
        ProviderResult(model_id="ext-medium"),
    ]
    assert await router.next_candidate(decision, failed_3, "error", 5000, 0.05) is None


@given(
    difficulty=st.floats(min_value=0.0, max_value=1.0),
    profile=st.sampled_from(list(PolicyProfile)),
)
@settings(max_examples=20)
@pytest.mark.asyncio
async def test_property_deterministic_exploit_and_no_rejected_in_ranked(
    difficulty: float, profile: PolicyProfile
) -> None:
    router = _make_router()
    req = RouteRequest(
        request_id="req_prop",
        tenant_id="t1",
        messages=[Message(role="user", content="test prompt")],
        profile=profile,
    )
    tenant = TenantState(tenant_id="t1", remaining_usd=5.0, per_request_cap_usd=0.05)
    analysis = _make_analysis(PrivacyClass.PUBLIC, difficulty)
    d1 = await router.decide(req, analysis, tenant)
    d2 = await router.decide(req, analysis, tenant)

    assert d1.chosen_model_id == d2.chosen_model_id
    rejected_ids = {r.model_id for r in d1.rejected}
    ranked_ids = {c.model_id for c in d1.ranked}
    assert rejected_ids.isdisjoint(ranked_ids)
