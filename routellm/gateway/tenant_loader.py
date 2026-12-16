"""TenantState resolution from Redis/Postgres or in-memory defaults."""

from __future__ import annotations

from typing import Protocol

from routellm.contracts.models import TenantState


class TenantLoader(Protocol):
    async def load(self, tenant_id: str) -> TenantState: ...


class DefaultTenantLoader:
    """In-memory TenantLoader for local dev, stubs, and tests."""

    def __init__(self, overrides: dict[str, TenantState] | None = None) -> None:
        self._overrides = overrides or {}

    async def load(self, tenant_id: str) -> TenantState:
        if tenant_id in self._overrides:
            return self._overrides[tenant_id]
        return TenantState(
            tenant_id=tenant_id,
            remaining_usd=5.0,
            per_request_cap_usd=0.05,
        )
