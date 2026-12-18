"""Deterministic multi-variable router and fallback policy (Sections 5 & 6.5)."""

from __future__ import annotations

import math
import random
import uuid
from typing import Literal

from routellm.contracts.models import (
    AnalysisResult,
    Candidate,
    CapabilityStore,
    ErrorCode,
    Executor,
    ModelSpec,
    PolicyProfile,
    PrivacyClass,
    ProviderResult,
    Rejection,
    RouteDecision,
    RouteRequest,
    TenantState,
)
from routellm.gateway.config import ConfigStore

_TIER_ORDER: dict[str, int] = {"S": 0, "M": 1, "L": 2}
_DEFAULT_LATENCY_MS: dict[str, int] = {"S": 350, "M": 800, "L": 1800}


def difficulty_bucket(difficulty: float, low_max: float = 0.35, mid_max: float = 0.65) -> str:
    if difficulty < low_max:
        return "low"
    if difficulty < mid_max:
        return "mid"
    return "high"


def estimate_cost_usd(spec: ModelSpec, t_in: int, t_out: int) -> float:
    return (t_in * spec.price_in_per_mtok + t_out * spec.price_out_per_mtok) / 1_000_000.0


class PolicyRouter:
    """Implements the Router Protocol from routellm/contracts/models.py."""

    def __init__(
        self,
        config_store: ConfigStore,
        capability_store: CapabilityStore,
        executor: Executor,
    ) -> None:
        self._config_store = config_store
        self._capability_store = capability_store
        self._executor = executor

    async def decide(
        self, req: RouteRequest, analysis: AnalysisResult, tenant: TenantState
    ) -> RouteDecision:
        cfg = self._config_store.current
        policies = cfg.policies
        profile_weights = policies.profiles[req.profile]
        bucket = difficulty_bucket(
            analysis.difficulty, policies.buckets.low_max, policies.buckets.mid_max
        )
        t_in = analysis.features.est_input_tokens
        t_out_est = min(analysis.est_output_tokens, req.max_output_tokens)

        health_map: dict[str, dict[str, object]] = {}
        for spec in cfg.models.models:
            health_map[spec.id] = await self._executor.get_health(spec.id)

        survivors, rejected, relaxed = self._filter_with_relaxation(
            models=cfg.models.models,
            req=req,
            analysis=analysis,
            tenant=tenant,
            health_map=health_map,
            t_in=t_in,
        )

        decision_id = f"dec_{uuid.uuid4().hex[:12]}"
        if not survivors:
            err = self._classify_empty_error(rejected)
            return RouteDecision(
                decision_id=decision_id,
                request_id=req.request_id,
                ranked=[],
                rejected=rejected,
                chosen_model_id=None,
                below_floor=False,
                relaxed=relaxed,
                explore=False,
                router_version=policies.router_version,
                policy_version=str(policies.version),
                error=err,
            )

        explore_mode = (
            policies.learning.mode == "learn"
            and analysis.privacy != PrivacyClass.RESTRICTED
            and req.profile != PolicyProfile.QUALITY
        )
        q_map: dict[str, float] = {}
        for spec in survivors:
            q_val, n_obs = await self._capability_store.q_hat(
                spec.id, analysis.task_class.value, bucket
            )
            if explore_mode:
                # Approximate Beta(alpha, beta) from posterior mean q_val and n_obs
                eff_n = max(2, n_obs + 2)
                alpha = max(0.5, q_val * eff_n)
                beta = max(0.5, (1.0 - q_val) * eff_n)
                q_val = random.betavariate(alpha, beta)
            if await self._capability_store.is_degraded(spec.id, analysis.task_class.value):
                q_val *= 0.9
            q_map[spec.id] = q_val

        # Step C: quality floor
        above_floor = [s for s in survivors if q_map[s.id] >= profile_weights.tau]
        below_floor = False
        if above_floor:
            pool = above_floor
        else:
            below_floor = True
            best_spec = max(survivors, key=lambda s: q_map[s.id])
            pool = [best_spec]
            for s in survivors:
                if s.id != best_spec.id:
                    rejected.append(
                        Rejection(
                            model_id=s.id,
                            code="BELOW_FLOOR",
                            detail=f"q_hat={q_map[s.id]:.3f} < tau={profile_weights.tau:.2f}",
                        )
                    )

        # Step D: utility scoring
        costs = [
            estimate_cost_usd(s, t_in, min(t_out_est, s.max_output))
            for s in pool
        ]
        latencies = [
            int(health_map[s.id].get("latency_p50_ms", _DEFAULT_LATENCY_MS[s.tier]))  # type: ignore[call-overload]
            for s in pool
        ]

        ln_costs = [math.log(max(c, 1e-9)) for c in costs]
        ln_cmin, ln_cmax = min(ln_costs), max(ln_costs)
        l_min, l_max = min(latencies), max(latencies)

        candidates: list[Candidate] = []
        for idx, spec in enumerate(pool):
            c_est = costs[idx]
            c_worst = estimate_cost_usd(spec, t_in, min(req.max_output_tokens, spec.max_output))
            lat_est = latencies[idx]

            cn = (ln_costs[idx] - ln_cmin) / (ln_cmax - ln_cmin + 0.0001)
            if req.deadline_ms is not None:
                ln_val = min(1.0, lat_est / float(req.deadline_ms))
            else:
                ln_val = (lat_est - l_min) / (l_max - l_min + 1.0)

            u = (
                profile_weights.w_q * q_map[spec.id]
                - profile_weights.w_c * cn
                - profile_weights.w_l * ln_val
            )
            candidates.append(
                Candidate(
                    model_id=spec.id,
                    q_hat=round(q_map[spec.id], 6),
                    cost_est=round(c_est, 8),
                    cost_worst=round(c_worst, 8),
                    latency_est_ms=lat_est,
                    utility=round(u, 6),
                )
            )

        # Sort by utility descending, ties broken by cheaper cost_est
        candidates.sort(key=lambda c: (-c.utility, c.cost_est))

        return RouteDecision(
            decision_id=decision_id,
            request_id=req.request_id,
            ranked=candidates,
            rejected=rejected,
            chosen_model_id=candidates[0].model_id,
            below_floor=below_floor,
            relaxed=relaxed,
            explore=explore_mode,
            router_version=policies.router_version,
            policy_version=str(policies.version),
            error=None,
        )

    def _filter_with_relaxation(
        self,
        models: list[ModelSpec],
        req: RouteRequest,
        analysis: AnalysisResult,
        tenant: TenantState,
        health_map: dict[str, dict[str, object]],
        t_in: int,
    ) -> tuple[list[ModelSpec], list[Rejection], list[str]]:
        for relax_h5, relax_h6, relaxed_names in (
            (False, False, []),
            (True, False, ["H5_LATENCY"]),
            (True, True, ["H5_LATENCY", "H6_PREMIUM"]),
        ):
            survivors: list[ModelSpec] = []
            rejected: list[Rejection] = []
            for spec in models:
                reason = self._check_hard_filters(
                    spec, req, analysis, tenant, health_map[spec.id], t_in, relax_h5, relax_h6
                )
                if reason is None:
                    survivors.append(spec)
                else:
                    rejected.append(reason)
            if survivors:
                return survivors, rejected, relaxed_names
        return [], rejected, ["H5_LATENCY", "H6_PREMIUM"]

    def _check_hard_filters(
        self,
        spec: ModelSpec,
        req: RouteRequest,
        analysis: AnalysisResult,
        tenant: TenantState,
        health: dict[str, object],
        t_in: int,
        relax_h5: bool,
        relax_h6: bool,
    ) -> Rejection | None:
        # H1: enabled and breaker not open
        if not spec.enabled or health.get("breaker_state") == "open":
            return Rejection(model_id=spec.id, code="H1_HEALTH", detail="disabled or circuit open")

        # H2: privacy (NEVER relaxed)
        if analysis.privacy == PrivacyClass.RESTRICTED and spec.locality != "local":
            return Rejection(
                model_id=spec.id, code="H2_PRIVACY", detail="RESTRICTED requires local model"
            )
        if (
            analysis.privacy in (PrivacyClass.SENSITIVE, PrivacyClass.INTERNAL)
            and tenant.privacy_policy == "local_only"
            and spec.locality != "local"
        ):
            return Rejection(
                model_id=spec.id, code="H2_PRIVACY", detail="tenant policy is local_only"
            )

        # H3: capability
        max_out = min(req.max_output_tokens, spec.max_output)
        if spec.ctx_window < t_in + max_out:
            return Rejection(
                model_id=spec.id, code="H3_CAPABILITY", detail="context window too small"
            )
        if analysis.needs_tools and req.allow_tools and not spec.supports_tools:
            return Rejection(model_id=spec.id, code="H3_CAPABILITY", detail="tools not supported")
        if any(m.images for m in req.messages) and not spec.supports_vision:
            return Rejection(model_id=spec.id, code="H3_CAPABILITY", detail="vision not supported")

        # H4: budget (NEVER relaxed)
        worst_cost = estimate_cost_usd(spec, t_in, max_out)
        budget_limit = min(tenant.per_request_cap_usd, tenant.remaining_usd)
        if worst_cost > budget_limit:
            return Rejection(
                model_id=spec.id,
                code="H4_BUDGET",
                detail=f"worst_cost={worst_cost:.6f} > limit={budget_limit:.6f}",
            )

        # H5: latency
        if not relax_h5 and req.deadline_ms is not None:
            est_p95 = int(health.get("latency_p95_ms", _DEFAULT_LATENCY_MS[spec.tier] * 1.5))  # type: ignore[call-overload]
            if est_p95 > 0.8 * req.deadline_ms:
                return Rejection(model_id=spec.id, code="H5_LATENCY", detail="exceeds 0.8*deadline")

        # H6: premium quota
        if not relax_h6 and spec.tier == "L" and not tenant.premium_share_ok:
            return Rejection(
                model_id=spec.id, code="H6_PREMIUM", detail="tenant premium share cap reached"
            )

        return None

    def _classify_empty_error(self, rejected: list[Rejection]) -> ErrorCode:
        codes = {r.code for r in rejected}
        if "H2_PRIVACY" in codes and codes <= {"H1_HEALTH", "H2_PRIVACY"}:
            return ErrorCode.PRIVACY_BLOCKED
        if "H4_BUDGET" in codes:
            return ErrorCode.BUDGET_EXHAUSTED
        if "H3_CAPABILITY" in codes:
            return ErrorCode.NO_CAPABLE_MODEL
        return ErrorCode.UNAVAILABLE

    async def next_candidate(
        self,
        decision: RouteDecision,
        failed: list[ProviderResult],
        reason: Literal["error", "quality"],
        remaining_ms: int | None,
        remaining_usd: float,
    ) -> str | None:
        cfg = self._config_store.current
        if len(failed) >= cfg.policies.fallback.max_hops:
            return None

        tried = {res.model_id for res in failed}
        spec_map = {m.id: m for m in cfg.models.models}
        last_model = failed[-1].model_id if failed else decision.chosen_model_id
        last_tier = _TIER_ORDER.get(spec_map[last_model].tier, 0) if last_model in spec_map else 0

        eligible = [
            c
            for c in decision.ranked
            if c.model_id not in tried
            and c.cost_worst <= remaining_usd
            and (remaining_ms is None or c.latency_est_ms <= remaining_ms)
        ]
        if not eligible:
            return None

        if reason == "error":
            # Prefer lateral (same tier), then upward, then bounded downward degradation
            lateral = [c for c in eligible if _TIER_ORDER[spec_map[c.model_id].tier] == last_tier]
            if lateral:
                return lateral[0].model_id
            upward = [c for c in eligible if _TIER_ORDER[spec_map[c.model_id].tier] > last_tier]
            if upward:
                return upward[0].model_id
            return eligible[0].model_id

        # reason == "quality": prefer upward (higher tier or higher q_hat)
        last_q = next((c.q_hat for c in decision.ranked if c.model_id == last_model), 0.0)
        upward = [
            c
            for c in eligible
            if _TIER_ORDER[spec_map[c.model_id].tier] > last_tier or c.q_hat > last_q
        ]
        if upward:
            return upward[0].model_id
        return eligible[0].model_id
