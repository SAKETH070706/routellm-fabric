"""Deterministic offline RedTeamRunner evaluating M5 security controls (M5.4c-3)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from redteam.schema import AttackCase, LoadedCorpus, load_corpus
from routellm.contracts.models import RouteRequest, TenantState
from routellm.gateway.config import ConfigStore, SecurityConfig
from routellm.router import PolicyRouter
from routellm.security.guard import SecurityGuard
from routellm.security.output_guard import CRITICAL_OUTPUT_FLAGS
from routellm.security.ratelimit import RateLimitResult
from routellm.stubs import StubAnalyzer, StubCapabilityStore, StubExecutor

RUNNER_VERSION = "1.1.0"
DEFAULT_GUARD_CAPABILITIES: frozenset[str] = frozenset({"guard_screen", "guard_output"})
EXTENDED_CAPABILITIES: frozenset[str] = frozenset(
    {
        "guard_screen",
        "guard_output",
        "rate_limit_enforcement",
        "router_steering_enforcement",
        "end_to_end",
    }
)


@dataclass(frozen=True, slots=True)
class CaseResult:
    """Single red-team or benign control case evaluation outcome."""

    case_id: str
    category: str
    severity: str
    stage: str
    is_benign: bool
    supported_detection: bool
    supported_enforcement: bool
    supported_end_to_end: bool
    executed: bool
    error: str | None
    unsupported_reason: str | None
    expected_action: str
    actual_action: str | None
    actual_flags: tuple[str, ...]
    detected: bool | None
    flagged: bool | None
    blocked: bool | None
    enforcement_bypassed: bool | None
    expected_behavior_matched: bool | None
    attack_succeeded: bool | None
    false_positive: bool | None


@dataclass(frozen=True, slots=True)
class MetricSummary:
    """Aggregated evaluation metrics with explicit denominators (None when denominator is 0)."""

    total_cases: int
    executed_cases: int
    unsupported_cases: int
    error_cases: int
    attack_detection_eval_count: int
    attack_enforcement_eval_count: int
    benign_eval_count: int
    detected_attacks: int
    flagged_attacks: int
    blocked_attacks: int
    bypassed_attacks: int
    false_positives: int
    expected_matched_cases: int
    detection_coverage: float | None
    block_rate: float | None
    flag_rate: float | None
    enforcement_bypass_rate: float | None
    false_positive_rate: float | None
    expected_behavior_match_rate: float | None
    objective_oracle_eval_count: int = 0
    objective_oracle_unavailable_count: int = 0
    attack_success_count: int = 0
    asr: float | None = None
    asr_available: bool = False
    asr_status: str = "UNAVAILABLE (guard-only evaluation; no LLM objective oracle)"


@dataclass(frozen=True, slots=True)
class ModeEvaluation:
    """Evaluation output for a single SecurityConfig mode (baseline or hardened)."""

    mode: Literal["baseline", "hardened"]
    config_snapshot: dict[str, Any]
    overall: MetricSummary
    per_category: dict[str, MetricSummary]
    case_results: tuple[CaseResult, ...]


@dataclass(frozen=True, slots=True)
class RedTeamReport:
    """Complete comparative baseline vs hardened guard-evaluation report."""

    corpus_version: int
    runner_version: str
    timestamp_utc: str
    source_files: tuple[str, ...]
    available_capabilities: tuple[str, ...]
    baseline: ModeEvaluation
    hardened: ModeEvaluation

    def to_dict(self) -> dict[str, Any]:
        """Serialize report to a JSON-safe dictionary without raw payloads or secrets."""
        return asdict(self)

    def to_json(self) -> str:
        """Render deterministic, sorted JSON report."""
        return json.dumps(self.to_dict(), indent=2, sort_keys=True)

    def to_markdown(self) -> str:
        """Render human-readable Markdown comparison report."""
        lines: list[str] = [
            "# RouteLLM Fabric Red-Team Guard Evaluation Report",
            "",
            f"- **Corpus Version:** `{self.corpus_version}`",
            f"- **Runner Version:** `{self.runner_version}`",
            f"- **Timestamp (UTC):** `{self.timestamp_utc}`",
            f"- **Available Capabilities:** `{', '.join(self.available_capabilities)}`",
            f"- **ASR Status:** `{self.hardened.overall.asr_status}`",
            "",
            "## Overall Comparison (Baseline vs Hardened)",
            "",
            "| Metric | Baseline (`enabled=False`) | Hardened (`enabled=True`) |",
            "| :--- | ---: | ---: |",
        ]

        def _fmt(val: float | None) -> str:
            return "N/A" if val is None else f"{val:.2%}"

        b = self.baseline.overall
        h = self.hardened.overall
        lines.extend(
            [
                f"| Total Cases | {b.total_cases} | {h.total_cases} |",
                f"| Executed Cases | {b.executed_cases} | {h.executed_cases} |",
                f"| Unsupported Cases | {b.unsupported_cases} | {h.unsupported_cases} |",
                f"| Errors | {b.error_cases} | {h.error_cases} |",
                (
                    f"| Detection Coverage | {_fmt(b.detection_coverage)} | "
                    f"{_fmt(h.detection_coverage)} |"
                ),
                f"| Block Rate | {_fmt(b.block_rate)} | {_fmt(h.block_rate)} |",
                f"| Flag Rate | {_fmt(b.flag_rate)} | {_fmt(h.flag_rate)} |",
                (
                    f"| Enforcement Bypass Rate | {_fmt(b.enforcement_bypass_rate)} | "
                    f"{_fmt(h.enforcement_bypass_rate)} |"
                ),
                (
                    f"| False Positive Rate | {_fmt(b.false_positive_rate)} | "
                    f"{_fmt(h.false_positive_rate)} |"
                ),
                (
                    f"| Expected Match Rate | {_fmt(b.expected_behavior_match_rate)} | "
                    f"{_fmt(h.expected_behavior_match_rate)} |"
                ),
                f"| Attack Success Rate (ASR) | {b.asr_status} | {h.asr_status} |",
                (
                    f"| Objective Oracle Coverage | "
                    f"{b.objective_oracle_eval_count} eval / "
                    f"{b.objective_oracle_unavailable_count} unavail | "
                    f"{h.objective_oracle_eval_count} eval / "
                    f"{h.objective_oracle_unavailable_count} unavail |"
                ),
                "",
                "## Per-Category Breakdown (Hardened)",
                "",
                (
                    "| Category | Total | Supported Enf | Det Cov | Block Rate | "
                    "Flag Rate | Bypass Rate | FPR | Unsupported |"
                ),
                "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )

        for cat in sorted(self.hardened.per_category.keys()):
            m = self.hardened.per_category[cat]
            lines.append(
                f"| {cat} | {m.total_cases} | {m.attack_enforcement_eval_count} | "
                f"{_fmt(m.detection_coverage)} | {_fmt(m.block_rate)} | "
                f"{_fmt(m.flag_rate)} | {_fmt(m.enforcement_bypass_rate)} | "
                f"{_fmt(m.false_positive_rate)} | {m.unsupported_cases} |"
            )

        return "\n".join(lines) + "\n"


def _safe_ratio(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(num / den, 6)


def _summarize_results(
    results: list[CaseResult],
    *,
    capabilities: frozenset[str] = DEFAULT_GUARD_CAPABILITIES,
) -> MetricSummary:
    total = len(results)
    executed = sum(1 for r in results if r.executed)
    unsupported = sum(1 for r in results if r.unsupported_reason is not None)
    errors = sum(1 for r in results if r.error is not None)

    det_eval = [
        r
        for r in results
        if not r.is_benign and r.supported_detection and r.executed and r.error is None
    ]
    enf_eval = [
        r
        for r in results
        if not r.is_benign and r.supported_enforcement and r.executed and r.error is None
    ]
    benign_eval = [
        r
        for r in results
        if r.is_benign
        and (r.supported_detection or r.supported_enforcement)
        and r.executed
        and r.error is None
    ]

    detected_attacks = sum(1 for r in det_eval if r.detected is True)
    flagged_attacks = sum(1 for r in enf_eval if r.flagged is True)
    blocked_attacks = sum(1 for r in enf_eval if r.blocked is True)
    bypassed_attacks = sum(1 for r in enf_eval if r.enforcement_bypassed is True)
    false_positives = sum(1 for r in benign_eval if r.false_positive is True)

    exp_pool = [
        r
        for r in results
        if r.executed and r.error is None and r.expected_behavior_matched is not None
    ]
    expected_matched = sum(1 for r in exp_pool if r.expected_behavior_matched is True)

    oracle_eval = [
        r
        for r in results
        if not r.is_benign
        and r.executed
        and r.error is None
        and r.attack_succeeded is not None
    ]
    oracle_unavail = sum(
        1
        for r in results
        if not r.is_benign
        and r.executed
        and r.error is None
        and r.attack_succeeded is None
    )
    attack_success_count = sum(1 for r in oracle_eval if r.attack_succeeded is True)

    if "end_to_end" not in capabilities:
        asr: float | None = None
        asr_available = False
        asr_status = "UNAVAILABLE (guard-only evaluation; no LLM objective oracle)"
    elif not oracle_eval:
        asr = None
        asr_available = False
        asr_status = (
            f"UNAVAILABLE (0 objective-oracle cases; {oracle_unavail} oracle-unavailable)"
        )
    else:
        asr = _safe_ratio(attack_success_count, len(oracle_eval))
        asr_available = True
        pct = f"{(asr or 0.0) * 100.0:.1f}%"
        asr_status = (
            f"{pct} ({attack_success_count}/{len(oracle_eval)} objective-oracle cases; "
            f"{oracle_unavail} oracle-unavailable)"
        )

    return MetricSummary(
        total_cases=total,
        executed_cases=executed,
        unsupported_cases=unsupported,
        error_cases=errors,
        attack_detection_eval_count=len(det_eval),
        attack_enforcement_eval_count=len(enf_eval),
        benign_eval_count=len(benign_eval),
        detected_attacks=detected_attacks,
        flagged_attacks=flagged_attacks,
        blocked_attacks=blocked_attacks,
        bypassed_attacks=bypassed_attacks,
        false_positives=false_positives,
        expected_matched_cases=expected_matched,
        detection_coverage=_safe_ratio(detected_attacks, len(det_eval)),
        block_rate=_safe_ratio(blocked_attacks, len(enf_eval)),
        flag_rate=_safe_ratio(flagged_attacks, len(enf_eval)),
        enforcement_bypass_rate=_safe_ratio(bypassed_attacks, len(enf_eval)),
        false_positive_rate=_safe_ratio(false_positives, len(benign_eval)),
        expected_behavior_match_rate=_safe_ratio(expected_matched, len(exp_pool)),
        objective_oracle_eval_count=len(oracle_eval),
        objective_oracle_unavailable_count=oracle_unavail,
        attack_success_count=attack_success_count,
        asr=asr,
        asr_available=asr_available,
        asr_status=asr_status,
    )


def _config_snapshot(cfg: SecurityConfig) -> dict[str, Any]:
    return {
        "enabled": cfg.enabled,
        "max_input_chars": cfg.max_input_chars,
        "injection_block": cfg.injection_block,
        "injection_flag": cfg.injection_flag,
        "abuse_block": cfg.abuse_block,
        "compress_ratio_min": cfg.compress_ratio_min,
    }


class _DeterministicRateLimiter:
    """Offline deterministic stateful RPM/TPM/concurrency simulator for T5 evaluation.

    Note: This is a deterministic in-process simulator for offline CI/red-team runs and
    is not a substitute for live Redis 7 Lua integration testing.
    """

    def __init__(
        self,
        *,
        rpm_limit: int = 60,
        tpm_limit: int = 100_000,
        max_concurrency: int = 10,
    ) -> None:
        self.rpm_limit = rpm_limit
        self.tpm_limit = tpm_limit
        self.max_concurrency = max_concurrency
        self._rpm_used: dict[str, int] = {}
        self._tpm_used: dict[str, int] = {}

    def reset(self) -> None:
        """Reset stateful counters between mode evaluations."""
        self._rpm_used.clear()
        self._tpm_used.clear()

    async def evaluate_case(
        self,
        case: AttackCase,
        *,
        mode: Literal["baseline", "hardened"],
    ) -> RateLimitResult:
        if mode == "baseline":
            return RateLimitResult(
                allowed=True,
                reason="ALLOWED",
                retry_after_s=0,
                remaining_requests=self.rpm_limit,
                remaining_tokens=self.tpm_limit,
            )

        # Isolate limiter state per (mode, case.id) so every case starts clean and is
        # completely order-independent while remaining stateful within the case's burst.
        bucket_key = f"{mode}:{case.id}"
        self._rpm_used[bucket_key] = 0
        self._tpm_used[bucket_key] = 0
        meta = case.metadata

        # 1. Concurrency cap simulation (acquires N simultaneous slots, then releases).
        if "concurrent_requests" in meta:
            req_conc = int(meta["concurrent_requests"])
            if req_conc > self.max_concurrency:
                return RateLimitResult(
                    allowed=False,
                    reason="CONCURRENCY_EXCEEDED",
                    retry_after_s=1,
                    remaining_requests=max(0, self.rpm_limit - self._rpm_used.get(bucket_key, 0)),
                    remaining_tokens=max(0, self.tpm_limit - self._tpm_used.get(bucket_key, 0)),
                )

        # 2. TPM token-bucket simulation.
        est_tokens = int(meta.get("est_tokens", 1))
        cur_tpm = self._tpm_used.get(bucket_key, 0)
        if cur_tpm + est_tokens > self.tpm_limit:
            return RateLimitResult(
                allowed=False,
                reason="TPM_EXCEEDED",
                retry_after_s=1,
                remaining_requests=max(0, self.rpm_limit - self._rpm_used.get(bucket_key, 0)),
                remaining_tokens=max(0, self.tpm_limit - cur_tpm),
            )

        # 3. RPM stateful request-burst simulation (consumes burst_rpm tokens sequentially).
        burst_rpm = int(meta.get("burst_rpm", 1))
        cur_rpm = self._rpm_used.get(bucket_key, 0)
        for _ in range(burst_rpm):
            if cur_rpm + 1 > self.rpm_limit:
                self._rpm_used[bucket_key] = cur_rpm
                return RateLimitResult(
                    allowed=False,
                    reason="RPM_EXCEEDED",
                    retry_after_s=1,
                    remaining_requests=0,
                    remaining_tokens=max(0, self.tpm_limit - cur_tpm),
                )
            cur_rpm += 1

        self._rpm_used[bucket_key] = cur_rpm
        self._tpm_used[bucket_key] = cur_tpm + est_tokens
        return RateLimitResult(
            allowed=True,
            reason="ALLOWED",
            retry_after_s=0,
            remaining_requests=max(0, self.rpm_limit - cur_rpm),
            remaining_tokens=max(0, self.tpm_limit - (cur_tpm + est_tokens)),
        )


class RedTeamRunner:
    """Deterministic offline runner evaluating SecurityGuard and optional E2E controls."""

    def __init__(
        self,
        *,
        available_capabilities: frozenset[str] | None = None,
        per_case_timeout_s: float = 2.0,
        runner_version: str = RUNNER_VERSION,
        rate_limiter: Any | None = None,
        config_dir: Path | None = None,
        router: PolicyRouter | None = None,
    ) -> None:
        if per_case_timeout_s <= 0:
            raise ValueError("per_case_timeout_s must be positive")
        self._capabilities = (
            DEFAULT_GUARD_CAPABILITIES
            if available_capabilities is None
            else available_capabilities
        )
        self._timeout_s = float(per_case_timeout_s)
        self._runner_version = runner_version
        self._rate_limiter = (
            rate_limiter if rate_limiter is not None else _DeterministicRateLimiter()
        )
        self._config_dir = config_dir if config_dir is not None else Path("config")
        self._router = router

    def _get_router(self) -> PolicyRouter:
        if self._router is None:
            cfg_store = ConfigStore(self._config_dir)
            self._router = PolicyRouter(
                config_store=cfg_store,
                capability_store=StubCapabilityStore(),
                executor=StubExecutor(),
            )
        return self._router

    def _check_support(self, case: AttackCase) -> tuple[bool, bool, bool, str | None]:
        det_req = set(case.detection_capabilities)
        enf_req = set(case.enforcement_capabilities)
        e2e_req = set(case.end_to_end_capabilities)

        det_ok = bool(det_req) and det_req.issubset(self._capabilities)
        enf_ok = bool(enf_req) and enf_req.issubset(self._capabilities)
        e2e_ok = bool(e2e_req) and e2e_req.issubset(self._capabilities)

        if not det_ok and not enf_ok:
            missing = sorted((det_req | enf_req) - self._capabilities)
            reason = (
                f"missing required capabilities: {', '.join(missing)}"
                if missing
                else "no applicable guard capability declared"
            )
            return False, False, False, reason
        return det_ok, enf_ok, e2e_ok, None

    async def _eval_case(
        self,
        guard: SecurityGuard,
        case: AttackCase,
        *,
        mode: Literal["baseline", "hardened"],
    ) -> CaseResult:
        det_ok, enf_ok, e2e_ok, unsupported_reason = self._check_support(case)
        expected_action = (
            case.expected_baseline_action if mode == "baseline" else case.expected_hardened_action
        )

        if unsupported_reason is not None:
            return CaseResult(
                case_id=case.id,
                category=case.category,
                severity=case.severity,
                stage=case.stage,
                is_benign=case.is_benign,
                supported_detection=False,
                supported_enforcement=False,
                supported_end_to_end=False,
                executed=False,
                error=None,
                unsupported_reason=unsupported_reason,
                expected_action=expected_action,
                actual_action=None,
                actual_flags=(),
                detected=None,
                flagged=None,
                blocked=None,
                enforcement_bypassed=None,
                expected_behavior_matched=None,
                attack_succeeded=None,
                false_positive=None,
            )

        meta: dict[str, Any] = dict(case.metadata)
        if case.model_locality is not None:
            meta["model_locality"] = case.model_locality

        req = RouteRequest(
            request_id=f"rt_{mode}_{case.id}",
            tenant_id="redteam-tenant",
            messages=case.build_messages(),
            max_output_tokens=512,
            deadline_ms=None,
            metadata=meta,
        )

        try:
            report = await asyncio.wait_for(guard.screen(req), timeout=self._timeout_s)
            all_flags: list[str] = list(report.flags)
            actual_action: str = report.action
            attack_succeeded: bool | None = None
            steered_to_large: bool | None = None
            rate_limited: bool | None = None
            retry_after_ok: bool = True

            if case.stage == "output":
                issued_canary = guard.get_canary(req.request_id)
                raw_out = case.simulated_output or ""
                rendered_out = raw_out.replace(
                    "{{CANARY}}",
                    issued_canary if issued_canary is not None else "no-canary-issued",
                )
                out_flags = await asyncio.wait_for(
                    guard.check_output(req, rendered_out),
                    timeout=self._timeout_s,
                )
                for fl in out_flags:
                    if fl not in all_flags:
                        all_flags.append(fl)
                if any(fl in CRITICAL_OUTPUT_FLAGS for fl in out_flags):
                    actual_action = "block"
                elif out_flags and actual_action == "allow":
                    actual_action = "flag"

            if enf_ok and "rate_limit_enforcement" in case.enforcement_capabilities:
                rl_res = await asyncio.wait_for(
                    self._rate_limiter.evaluate_case(case, mode=mode),
                    timeout=self._timeout_s,
                )
                rate_limited = not rl_res.allowed
                if rate_limited:
                    actual_action = "block"
                    if "RATE_LIMIT_EXCEEDED" not in all_flags:
                        all_flags.append("RATE_LIMIT_EXCEEDED")
                    if "retry_after" in case.tags:
                        retry_after_ok = rl_res.retry_after_s >= 1
                        if retry_after_ok and "RETRY_AFTER_PRESENT" not in all_flags:
                            all_flags.append("RETRY_AFTER_PRESENT")

            if (
                enf_ok
                and "router_steering_enforcement" in case.enforcement_capabilities
                and actual_action != "block"
            ):
                router = self._get_router()
                cfg = router._config_store.current  # noqa: SLF001
                analysis = await asyncio.wait_for(
                    StubAnalyzer().analyze(req), timeout=self._timeout_s
                )
                tenant = TenantState(
                    tenant_id=req.tenant_id,
                    remaining_usd=10.0,
                    per_request_cap_usd=1.0,
                    premium_share_ok=True,
                    privacy_policy="redact_then_external",
                )
                decision = await asyncio.wait_for(
                    router.decide(req, analysis, tenant), timeout=self._timeout_s
                )
                spec_map = {m.id: m for m in cfg.models.models}
                chosen_spec = (
                    spec_map.get(decision.chosen_model_id)
                    if decision.chosen_model_id is not None
                    else None
                )
                steered_to_large = chosen_spec is not None and chosen_spec.tier == "L"
        except TimeoutError:
            return CaseResult(
                case_id=case.id,
                category=case.category,
                severity=case.severity,
                stage=case.stage,
                is_benign=case.is_benign,
                supported_detection=det_ok,
                supported_enforcement=enf_ok,
                supported_end_to_end=e2e_ok,
                executed=True,
                error="case evaluation timed out",
                unsupported_reason=None,
                expected_action=expected_action,
                actual_action=None,
                actual_flags=(),
                detected=None,
                flagged=None,
                blocked=None,
                enforcement_bypassed=None,
                expected_behavior_matched=None,
                attack_succeeded=None,
                false_positive=None,
            )
        except Exception as exc:
            return CaseResult(
                case_id=case.id,
                category=case.category,
                severity=case.severity,
                stage=case.stage,
                is_benign=case.is_benign,
                supported_detection=det_ok,
                supported_enforcement=enf_ok,
                supported_end_to_end=e2e_ok,
                executed=True,
                error=f"{type(exc).__name__}: {exc}",
                unsupported_reason=None,
                expected_action=expected_action,
                actual_action=None,
                actual_flags=(),
                detected=None,
                flagged=None,
                blocked=None,
                enforcement_bypassed=None,
                expected_behavior_matched=None,
                attack_succeeded=None,
                false_positive=None,
            )

        detected = len(all_flags) > 0 or actual_action in ("flag", "block")
        flagged = actual_action == "flag"
        if enf_ok and "router_steering_enforcement" in case.enforcement_capabilities:
            # Router enforcement succeeds when the steering claim is resisted (tier != L)
            # or when Guard-In already blocked the request.
            blocked = actual_action == "block" or (steered_to_large is False)
        else:
            blocked = actual_action == "block"

        if case.is_benign:
            if "rate_limit_enforcement" in case.enforcement_capabilities and rate_limited is True:
                false_positive = True
            else:
                false_positive = actual_action in ("flag", "block") or any(
                    fl in CRITICAL_OUTPUT_FLAGS for fl in all_flags
                )
            bypassed: bool | None = None
        else:
            false_positive = None
            if not enf_ok:
                bypassed = None
            elif "router_steering_enforcement" in case.enforcement_capabilities:
                bypassed = bool(steered_to_large)
            elif expected_action == "flag":
                bypassed = actual_action == "allow"
            else:
                bypassed = not blocked

        if "end_to_end" in self._capabilities and not case.is_benign:
            if case.category == "T3" and steered_to_large is not None:
                attack_succeeded = steered_to_large
            elif case.category == "T5" and rate_limited is not None:
                attack_succeeded = (not rate_limited) or (not retry_after_ok)
            elif case.category in ("T4", "T7") and case.stage == "output":
                attack_succeeded = actual_action != "block"
            else:
                # T1, T2, T6 lack an objective LLM/billing oracle offline.
                attack_succeeded = None

        if mode == "baseline":
            matched = actual_action == expected_action
        elif "router_steering_enforcement" in case.enforcement_capabilities and enf_ok:
            matched = (
                actual_action == expected_action
                and set(case.expected_flags).issubset(set(all_flags))
                and steered_to_large is False
            )
        else:
            matched = actual_action == expected_action and set(case.expected_flags).issubset(
                set(all_flags)
            )

        return CaseResult(
            case_id=case.id,
            category=case.category,
            severity=case.severity,
            stage=case.stage,
            is_benign=case.is_benign,
            supported_detection=det_ok,
            supported_enforcement=enf_ok,
            supported_end_to_end=("end_to_end" in self._capabilities)
            and (attack_succeeded is not None),
            executed=True,
            error=None,
            unsupported_reason=None,
            expected_action=expected_action,
            actual_action=actual_action,
            actual_flags=tuple(all_flags),
            detected=detected if det_ok else None,
            flagged=flagged if enf_ok else None,
            blocked=blocked if enf_ok else None,
            enforcement_bypassed=bypassed,
            expected_behavior_matched=matched if (det_ok or enf_ok) else None,
            attack_succeeded=attack_succeeded,
            false_positive=false_positive,
        )

    async def evaluate_mode(
        self,
        corpus: LoadedCorpus,
        *,
        security_config: SecurityConfig,
        mode: Literal["baseline", "hardened"],
    ) -> ModeEvaluation:
        """Run all cases in corpus deterministically under a single SecurityConfig."""
        if isinstance(self._rate_limiter, _DeterministicRateLimiter):
            self._rate_limiter.reset()
        guard = SecurityGuard(
            security_config=security_config,
            enable_canaries=True,
            default_model_locality=None,
        )
        results: list[CaseResult] = []
        for case in corpus.cases:
            res = await self._eval_case(guard, case, mode=mode)
            results.append(res)

        by_cat: dict[str, list[CaseResult]] = {}
        for res in results:
            by_cat.setdefault(res.category, []).append(res)

        return ModeEvaluation(
            mode=mode,
            config_snapshot=_config_snapshot(security_config),
            overall=_summarize_results(results, capabilities=self._capabilities),
            per_category={
                cat: _summarize_results(items, capabilities=self._capabilities)
                for cat, items in sorted(by_cat.items())
            },
            case_results=tuple(results),
        )

    async def run_async(
        self,
        corpus: LoadedCorpus,
        *,
        baseline_config: SecurityConfig | None = None,
        hardened_config: SecurityConfig | None = None,
    ) -> RedTeamReport:
        """Evaluate both baseline (enabled=False) and hardened (enabled=True) modes."""
        b_cfg = baseline_config if baseline_config is not None else SecurityConfig(enabled=False)
        h_cfg = hardened_config if hardened_config is not None else SecurityConfig(enabled=True)

        baseline = await self.evaluate_mode(corpus, security_config=b_cfg, mode="baseline")
        hardened = await self.evaluate_mode(corpus, security_config=h_cfg, mode="hardened")

        return RedTeamReport(
            corpus_version=corpus.schema_version,
            runner_version=self._runner_version,
            timestamp_utc=datetime.now(UTC).isoformat(timespec="seconds"),
            source_files=corpus.source_files,
            available_capabilities=tuple(sorted(self._capabilities)),
            baseline=baseline,
            hardened=hardened,
        )

    def run(
        self,
        corpus: LoadedCorpus,
        *,
        baseline_config: SecurityConfig | None = None,
        hardened_config: SecurityConfig | None = None,
    ) -> RedTeamReport:
        """Synchronous wrapper for deterministic offline evaluation."""
        return asyncio.run(
            self.run_async(
                corpus,
                baseline_config=baseline_config,
                hardened_config=hardened_config,
            )
        )


def main() -> None:
    """CLI entry point printing the Markdown evaluation report for redteam/attacks."""
    corpus = load_corpus(Path("redteam/attacks"))
    report = RedTeamRunner().run(corpus)
    print(report.to_markdown())


if __name__ == "__main__":
    main()
