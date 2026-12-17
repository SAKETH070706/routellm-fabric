"""M5.5 Phase 2 — Full-stack authentication & tenant-isolation E2E tests.

Exercises real FastAPI gateway wiring (including main.app), ApiKeyService,
require_api_key, RedisPostgresTenantLoader, and Section 10.2 error envelopes
against live PostgreSQL 16 and Redis 7.
"""

from __future__ import annotations

import importlib
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import Depends
from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from routellm.db.models import ApiKey, DecisionRecord, ModelCallRecord, RequestRecord, Tenant
from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.providers import CircuitBreaker, MockProvider, OpenAICompatibleExecutor
from routellm.security import (
    ApiKeyService,
    AuditLedgerService,
    RedisBudgetGuard,
    RedisPostgresTenantLoader,
    SecurityGuard,
    require_api_key,
)

ROOT = Path(__file__).resolve().parents[2]
REDIS_URL = os.environ.get("REDIS_URL", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")

pytestmark = pytest.mark.skipif(
    not (REDIS_URL and DATABASE_URL),
    reason="REDIS_URL and DATABASE_URL required for full-stack auth/tenant E2E",
)


async def _cleanup_pg_tenant(*tenant_ids: str) -> None:
    if not tenant_ids:
        return
    engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            for tid in tenant_ids:
                req_ids = [
                    r[0]
                    for r in (
                        await conn.execute(
                            text("SELECT id FROM requests WHERE tenant_id = :tid"), {"tid": tid}
                        )
                    ).fetchall()
                ]
                if req_ids:
                    await conn.execute(
                        delete(ModelCallRecord).where(ModelCallRecord.request_id.in_(req_ids))
                    )
                    await conn.execute(
                        delete(DecisionRecord).where(DecisionRecord.request_id.in_(req_ids))
                    )
                await conn.execute(delete(RequestRecord).where(RequestRecord.tenant_id == tid))
                await conn.execute(delete(ApiKey).where(ApiKey.tenant_id == tid))
                await conn.execute(delete(Tenant).where(Tenant.id == tid))
    finally:
        await engine.dispose()


def _cleanup_redis_sync(*tokens: str) -> None:
    import redis

    client = redis.from_url(REDIS_URL)
    try:
        for tok in tokens:
            keys = list(client.scan_iter(match=f"*{tok}*"))
            if keys:
                client.delete(*keys)
            client.srem("budget:tenants", tok)
            from routellm.security.budget import _TENANTS_ZSET_KEY

            client.zrem(_TENANTS_ZSET_KEY, tok)
    finally:
        client.close()


def _make_mock_cfg_dir(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name in ("policies.yaml", "tools.yaml"):
        (tmp_path / name).write_text((ROOT / "config" / name).read_text(encoding="utf-8"))
    raw_models = yaml.safe_load((ROOT / "config" / "models.yaml").read_text(encoding="utf-8"))
    for model in raw_models.get("models", []):
        model["provider"] = "mock"
    (tmp_path / "models.yaml").write_text(yaml.safe_dump(raw_models), encoding="utf-8")
    return tmp_path


@contextmanager
def _reloaded_main_app(
    monkeypatch: pytest.MonkeyPatch,
    *,
    auth_enabled: bool,
    cfg_dir: Path | None = None,
) -> Iterator[Any]:
    import routellm.gateway.main as main_mod

    monkeypatch.setenv("ROUTELLM_AUTH_ENABLED", "true" if auth_enabled else "false")
    if cfg_dir is not None:
        monkeypatch.setenv("ROUTELLM_CONFIG_DIR", str(cfg_dir))
    reloaded = importlib.reload(main_mod)
    try:
        yield reloaded.app
    finally:
        monkeypatch.undo()
        importlib.reload(main_mod)


class TestMainAppAuthAndWiring:
    """Validate real routellm.gateway.main:app wiring, app.state, and auth modes."""

    @pytest.mark.asyncio
    async def test_main_app_populates_m5_app_state_and_auth_disabled_mode(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with _reloaded_main_app(monkeypatch, auth_enabled=False) as app:
            assert hasattr(app.state, "db_session_factory")
            assert hasattr(app.state, "api_key_service")
            assert hasattr(app.state, "audit_ledger")
            assert hasattr(app.state, "login_rate_limiter")
            assert hasattr(app.state, "password_hasher")

            # Auth-disabled mode preserves offline/dev unauthenticated /v1/models access.
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    models_resp = await client.get("/v1/models")
                    assert models_resp.status_code == 200
                    assert len(models_resp.json()["data"]) >= 1

    @pytest.mark.asyncio
    async def test_main_app_enforces_api_key_auth_lifecycle_and_envelopes(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tenant_id = f"p2_auth_{uuid.uuid4().hex[:8]}"
        cfg_dir = _make_mock_cfg_dir(tmp_path)

        engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        try:
            async with factory() as session:
                session.add(
                    Tenant(
                        id=tenant_id,
                        name="Phase2 Auth Tenant",
                        daily_budget_usd=Decimal("5.000000"),
                        per_request_cap_usd=Decimal("0.500000"),
                    )
                )
                await session.commit()
            svc = ApiKeyService(factory)
            created = await svc.create_key(tenant_id=tenant_id, role="client")
            key_id, raw_key = created.id, created.raw_key

            with _reloaded_main_app(monkeypatch, auth_enabled=True, cfg_dir=cfg_dir) as app:
                async with app.router.lifespan_context(app):
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://test"
                    ) as client:
                        # 1. Missing API key -> 401 Section 10.2 envelope
                        missing = await client.post(
                            "/v1/chat/completions",
                            json={
                                "model": "auto",
                                "messages": [{"role": "user", "content": "hi"}],
                            },
                        )
                        assert missing.status_code == 401
                        err = missing.json()["error"]
                        assert err["code"] == "HTTP_401"
                        assert missing.json()["detail"]["error"]["code"] == "UNAUTHORIZED"
                        assert "request_id" in err
                        assert raw_key not in missing.text

                        # 2. Invalid API key -> 401 Section 10.2 envelope without key leakage
                        bad_key = "rlf_" + "invalidkey0000000000000000"
                        invalid = await client.get(
                            "/v1/models", headers={"X-API-Key": bad_key}
                        )
                        assert invalid.status_code == 401
                        assert invalid.json()["error"]["code"] == "HTTP_401"
                        assert invalid.json()["detail"]["error"]["code"] == "UNAUTHORIZED"
                        assert bad_key not in invalid.text

                        # 3. Valid API key -> 200 on /v1/models and /v1/chat/completions
                        ok_models = await client.get(
                            "/v1/models", headers={"Authorization": f"Bearer {raw_key}"}
                        )
                        assert ok_models.status_code == 200

                        ok_chat = await client.post(
                            "/v1/chat/completions",
                            headers={
                                "X-API-Key": raw_key,
                                "X-Request-Id": f"req_p2_{uuid.uuid4().hex[:8]}",
                            },
                            json={
                                "model": "auto",
                                "messages": [{"role": "user", "content": "2+2"}],
                            },
                        )
                        assert ok_chat.status_code == 200
                        assert ok_chat.json()["choices"][0]["message"]["content"]

                        # 4. Revoked API key -> immediately rejected (401)
                        await svc.revoke_key(key_id)
                        revoked = await client.post(
                            "/v1/chat/completions",
                            headers={"X-API-Key": raw_key},
                            json={
                                "model": "auto",
                                "messages": [{"role": "user", "content": "2+2"}],
                            },
                        )
                        assert revoked.status_code == 401
                        assert revoked.json()["error"]["code"] == "HTTP_401"
        finally:
            await engine.dispose()
            _cleanup_redis_sync(tenant_id)
            await _cleanup_pg_tenant(tenant_id)


class TestTenantIsolationAndCacheInvalidationE2E:
    """Validate multi-tenant isolation, independent budgets, and cache invalidation E2E."""

    @pytest.mark.asyncio
    async def test_cross_tenant_isolation_independent_budgets_and_cache_invalidation(
        self, tmp_path: Path
    ) -> None:
        import redis.asyncio as aioredis

        t_a = f"p2_ta_{uuid.uuid4().hex[:8]}"
        t_b = f"p2_tb_{uuid.uuid4().hex[:8]}"
        cfg_dir = _make_mock_cfg_dir(tmp_path)
        cfg_store = ConfigStore(cfg_dir)

        engine = create_async_engine(DATABASE_URL, pool_pre_ping=True)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        redis_client = aioredis.from_url(REDIS_URL)
        try:
            async with factory() as session:
                session.add_all(
                    [
                        Tenant(
                            id=t_a,
                            name="Tenant A",
                            daily_budget_usd=Decimal("0.000000"),
                            per_request_cap_usd=Decimal("0.000000"),
                            privacy_policy="redact_then_external",
                        ),
                        Tenant(
                            id=t_b,
                            name="Tenant B",
                            daily_budget_usd=Decimal("5.000000"),
                            per_request_cap_usd=Decimal("0.500000"),
                            privacy_policy="redact_then_external",
                        ),
                    ]
                )
                await session.commit()

            key_svc = ApiKeyService(factory)
            key_a = await key_svc.create_key(tenant_id=t_a, role="client")
            key_b = await key_svc.create_key(tenant_id=t_b, role="client")

            loader = RedisPostgresTenantLoader(factory, redis_client)
            budget = RedisBudgetGuard(redis_client)
            guard = SecurityGuard(
                budget_guard=budget,
                tenant_loader=loader,
                config_store=cfg_store,
            )
            executor = OpenAICompatibleExecutor(
                config_store=cfg_store,
                breaker=CircuitBreaker(config=cfg_store.current.policies.breaker),
                mock_provider=MockProvider(seed=42),
            )
            app = create_app(
                config_dir=cfg_dir,
                config_store=cfg_store,
                guard=guard,
                executor=executor,
                tenant_loader=loader,
                audit_ledger=AuditLedgerService(factory),
                v1_dependencies=[Depends(require_api_key)],
            )
            app.state.api_key_service = key_svc

            # Disable local models in cfg_store to verify paid-budget tenant isolation.
            paid_cfg_dir = _make_mock_cfg_dir(tmp_path / "paid")
            raw = yaml.safe_load((paid_cfg_dir / "models.yaml").read_text(encoding="utf-8"))
            for m in raw["models"]:
                if m.get("locality") == "local":
                    m["enabled"] = False
            (paid_cfg_dir / "models.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
            paid_cfg = ConfigStore(paid_cfg_dir)
            paid_app = create_app(
                config_dir=paid_cfg_dir,
                config_store=paid_cfg,
                guard=SecurityGuard(
                    budget_guard=budget,
                    tenant_loader=loader,
                    config_store=paid_cfg,
                ),
                executor=OpenAICompatibleExecutor(
                    config_store=paid_cfg,
                    breaker=CircuitBreaker(config=paid_cfg.current.policies.breaker),
                    mock_provider=MockProvider(seed=42),
                ),
                tenant_loader=loader,
                v1_dependencies=[Depends(require_api_key)],
            )
            paid_app.state.api_key_service = key_svc

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=paid_app), base_url="http://test"
            ) as client:
                # Tenant A has $0 budget and no local models -> 402 BUDGET_EXHAUSTED
                resp_a = await client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": key_a.raw_key},
                    json={
                        "model": "auto:quality",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )
                assert resp_a.status_code == 402
                assert resp_a.json()["error"]["code"] == "BUDGET_EXHAUSTED"

                # Tenant B has redact_then_external + $5 budget -> 200 OK
                resp_b = await client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": key_b.raw_key},
                    json={
                        "model": "auto:quality",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )
                assert resp_b.status_code == 200

                # Update Tenant A in PostgreSQL and invalidate cache -> Tenant A now succeeds.
                async with factory() as session:
                    row_a = await session.get(Tenant, t_a)
                    assert row_a is not None
                    row_a.privacy_policy = "redact_then_external"
                    row_a.daily_budget_usd = Decimal("5.000000")
                    row_a.per_request_cap_usd = Decimal("0.500000")
                    await session.commit()
                await loader.invalidate(t_a)

                resp_a2 = await client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": key_a.raw_key},
                    json={
                        "model": "auto:quality",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )
                assert resp_a2.status_code == 200

                # Delete Tenant B from PG and invalidate cache -> missing tenant fails closed.
                await loader.invalidate(t_b)
                async with factory() as session:
                    await session.execute(delete(ApiKey).where(ApiKey.tenant_id == t_b))
                    await session.execute(delete(Tenant).where(Tenant.id == t_b))
                    await session.commit()
                # Key B was deleted with Tenant B -> 401 (fail closed).
                resp_b_missing = await client.post(
                    "/v1/chat/completions",
                    headers={"X-API-Key": key_b.raw_key},
                    json={
                        "model": "auto:quality",
                        "messages": [{"role": "user", "content": "hi"}],
                    },
                )
                assert resp_b_missing.status_code == 401

            assert app is not None
        finally:
            await redis_client.aclose()
            await engine.dispose()
            _cleanup_redis_sync(t_a, t_b)
            await _cleanup_pg_tenant(t_a, t_b)
