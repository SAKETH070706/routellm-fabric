"""M5 security adapter: delegates to M5 Guard when present while preserving M3 PII safety."""

from __future__ import annotations

from dataclasses import dataclass

from routellm.contracts.models import Guard, RiskReport, RouteRequest, TenantState


@dataclass(frozen=True)
class M5ScreenOutcome:
    """Normalized security screen outcome."""

    allowed: bool
    flagged: bool
    flags: list[str]
    risk_report: RiskReport


class M5SecurityAdapter:
    """Reuses M5 Guard when wired; fails safely without bypassing M5 policies."""

    def __init__(self, guard: Guard | None = None) -> None:
        self._guard = guard

    @property
    def has_guard(self) -> bool:
        return self._guard is not None

    async def screen_request(self, req: RouteRequest) -> M5ScreenOutcome:
        if self._guard is not None:
            report = await self._guard.screen(req)
            return M5ScreenOutcome(
                allowed=report.action != "block",
                flagged=report.action == "flag",
                flags=list(report.flags),
                risk_report=report,
            )
        return M5ScreenOutcome(
            allowed=True,
            flagged=False,
            flags=[],
            risk_report=RiskReport(action="allow"),
        )

    async def check_output(self, req: RouteRequest, text: str) -> list[str]:
        if self._guard is not None:
            return await self._guard.check_output(req, text)
        return []

    def allows_external_after_redaction(self, tenant: TenantState | None) -> bool:
        if tenant is None:
            return True
        return tenant.privacy_policy == "redact_then_external"
