"""ASGI entrypoint for uvicorn (uvicorn routellm.gateway.main:app)."""

from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from routellm.analyzer import RequestAnalyzer
from routellm.contracts.models import Guard, TaskClass, Tool
from routellm.db.models import Tenant
from routellm.db.writer import AsyncBatchedWriter, flush_ordered_records
from routellm.evaluation import BetaCapabilityStore, InMemoryBackend, InMemoryCache, SyncGate
from routellm.gateway.admin import AdminTelemetryStore, build_admin_router
from routellm.gateway.app import create_app
from routellm.gateway.config import ConfigStore
from routellm.gateway.tenant_loader import TenantLoader
from routellm.providers import (
    CircuitBreaker,
    MockProvider,
    OpenAICompatibleExecutor,
    build_mock_control_router,
)
from routellm.security import (
    ApiKeyService,
    AuditLedgerService,
    JWTConfig,
    JWTService,
    KeyRing,
    PasswordHasher,
    RedisBudgetGuard,
    RedisPostgresTenantLoader,
    RedisRateLimiter,
    RefreshTokenStore,
    SecurityGuard,
    TextCipher,
    auth_router,
    install_log_redaction,
    keys_router,
    ledger_router,
    require_admin,
    require_api_key,
    require_viewer,
    security_router,
)
from routellm.tools import CalculatorTool, ImageGenerationTool, KnowledgeSearchTool, WebSearchTool

install_log_redaction()

if "PYTEST_CURRENT_TEST" not in os.environ:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass

_config_dir = Path(os.environ.get("ROUTELLM_CONFIG_DIR", "config"))
_config_store = ConfigStore(_config_dir)

if "PYTEST_CURRENT_TEST" not in os.environ:
    # Auto-enable OpenRouter free-tier models when OPENROUTER_API_KEY is present,
    # and skip unkeyed external providers when another keyed external provider exists.
    _specs = _config_store.current.models.models
    for _spec in _specs:
        if (
            _spec.provider == "openrouter"
            and _spec.api_key_env
            and os.environ.get(_spec.api_key_env)
        ):
            _spec.enabled = True
    _has_keyed_external = any(
        _spec.enabled
        and _spec.locality == "external"
        and _spec.api_key_env
        and os.environ.get(_spec.api_key_env)
        for _spec in _specs
    )
    _ollama_url = os.environ.get("OLLAMA_BASE_URL", "").strip()
    if _has_keyed_external:
        for _spec in _specs:
            if _spec.api_key_env and not os.environ.get(_spec.api_key_env):
                _spec.enabled = False
            elif _spec.provider == "mock":
                _spec.enabled = False
            elif _spec.provider == "ollama":
                if _ollama_url:
                    _spec.base_url = _ollama_url
                    _spec.enabled = True
                else:
                    _spec.enabled = False
    elif _ollama_url:
        for _spec in _specs:
            if _spec.provider == "ollama":
                _spec.base_url = _ollama_url
                _spec.enabled = True
_mock_provider = MockProvider()
_redis_url = os.environ.get("REDIS_URL")
_database_url = os.environ.get("DATABASE_URL")
_redis_client: Any = Redis.from_url(_redis_url) if _redis_url else None

_session_factory: async_sessionmaker[AsyncSession] | None = None
_writer: AsyncBatchedWriter | None = None
_audit_ledger: AuditLedgerService | None = None
_retain_text_resolver = None

if _database_url:
    _engine = create_async_engine(_database_url, pool_pre_ping=True)
    _session_factory = async_sessionmaker(_engine, expire_on_commit=False)

    async def _flush_records(batch: list[Any]) -> None:
        assert _session_factory is not None
        async with _session_factory() as session:
            await flush_ordered_records(session, batch)

    _writer = AsyncBatchedWriter(flush_fn=_flush_records)
    _audit_ledger = AuditLedgerService(session_factory=_session_factory)

    async def _resolve_retain_text(tenant_id: str) -> bool:
        assert _session_factory is not None
        async with _session_factory() as session:
            val = await session.scalar(
                select(Tenant.retain_text).where(Tenant.id == tenant_id)
            )
            return bool(val)

    _retain_text_resolver = _resolve_retain_text

_breaker = CircuitBreaker(
    config=_config_store.current.policies.breaker,
    redis_client=_redis_client,
)
_executor = OpenAICompatibleExecutor(
    config_store=_config_store,
    breaker=_breaker,
    mock_provider=_mock_provider,
)
_prior_overrides: dict[tuple[str, str, str], tuple[float, float]] = {}
if "PYTEST_CURRENT_TEST" not in os.environ:
    for _spec in _config_store.current.models.models:
        for _bucket, _ab in _spec.priors.items():
            if len(_ab) == 2 and _ab[0] > 0 and _ab[1] > 0:
                for _tc in TaskClass:
                    _prior_overrides[(_spec.id, _tc.value, _bucket)] = (
                        float(_ab[0]),
                        float(_ab[1]),
                    )

_capability_store = BetaCapabilityStore(
    backend=InMemoryBackend(),
    cache=InMemoryCache(),
    prior_overrides=_prior_overrides or None,
)
_evaluator = SyncGate()
_analyzer = RequestAnalyzer()
_web_cfg = _config_store.current.tools.tools.get("web_search")
_kb_cfg = _config_store.current.tools.tools.get("kb_retrieval")
_img_cfg = _config_store.current.tools.tools.get("image_generation")
_docs_dir = _config_dir.parent / "docs"
_uploads_dir = _config_dir.parent / "data" / "uploads"
_tools: dict[str, Tool] = {
    "calculator": CalculatorTool(),
    "kb_retrieval": KnowledgeSearchTool(
        knowledge_dir=_docs_dir if _docs_dir.exists() else None,
        upload_dir=_uploads_dir,
        top_k=max(6, _kb_cfg.top_k if _kb_cfg else 6),
        chunk_size=700,
        overlap=120,
    ),
    "web_search": WebSearchTool(
        enabled=bool(_web_cfg.enabled) if _web_cfg else False,
        timeout_s=_web_cfg.timeout_s if _web_cfg else 5.0,
    ),
    "image_generation": ImageGenerationTool(
        enabled=bool(_img_cfg.enabled) if _img_cfg else True,
        timeout_s=_img_cfg.timeout_s if _img_cfg else 45.0,
    ),
}
_telemetry = AdminTelemetryStore()
_bench_report_path = Path("data/bench/reports/report.json")
if _bench_report_path.exists():
    try:
        _raw_report = json.loads(_bench_report_path.read_text(encoding="utf-8"))
        if isinstance(_raw_report, dict) and isinstance(_raw_report.get("systems"), list):
            _normalized_systems = [
                {
                    **s,
                    "system": s.get("system") or s.get("system_name") or s.get("system_id", ""),
                    "is_ours": bool(
                        s.get("is_ours", s.get("system_id") in ("S6", "S7", "S8"))
                    ),
                    "avg_quality": float(
                        s.get("avg_quality") or s.get("avg_score") or s.get("pass_rate") or 0.0
                    ),
                    "total_cost_usd": float(s.get("total_cost_usd") or 0.0),
                    "cost_savings_pct": float(
                        s.get("cost_savings_pct") or s.get("savings_vs_s3_pct") or 0.0
                    ),
                    "fallback_rate_pct": round(
                        float(
                            s.get("fallback_rate_pct")
                            or (float(s.get("fallback_rate") or 0.0) * 100.0)
                        ),
                        2,
                    ),
                    "hallucination_rate_pct": float(s.get("hallucination_rate_pct") or 0.0),
                    "p50_latency_ms": round(float(s.get("p50_latency_ms") or 0.0), 1),
                    "p95_latency_ms": round(float(s.get("p95_latency_ms") or 0.0), 1),
                }
                for s in _raw_report["systems"]
                if isinstance(s, dict)
            ]
            _raw_cats = _raw_report.get("category_breakdown", [])
            _by_sys_cat: dict[tuple[str, str], dict[str, Any]] = {}
            if isinstance(_raw_cats, list):
                for _c in _raw_cats:
                    if isinstance(_c, dict) and "system_id" in _c and "category" in _c:
                        _by_sys_cat[(str(_c["system_id"]), str(_c["category"]))] = _c
            _cat_names = sorted({cat for _, cat in _by_sys_cat})
            _normalized_cats: list[dict[str, Any]] = []
            for _cat_name in _cat_names:
                _s7 = _by_sys_cat.get(("S7", _cat_name)) or _by_sys_cat.get(("S8", _cat_name))
                _s3 = _by_sys_cat.get(("S3", _cat_name))
                if not _s7 or not _s3:
                    continue
                _s7_cost = float(_s7.get("total_cost_usd") or 0.0)
                _s3_cost = float(_s3.get("total_cost_usd") or 0.0)
                _sav_pct = ((1.0 - _s7_cost / _s3_cost) * 100.0) if _s3_cost > 0 else 0.0
                _dom_tier = "S" if _sav_pct >= 70.0 else ("M" if _sav_pct >= 30.0 else "L")
                _normalized_cats.append(
                    {
                        "category": _cat_name,
                        "count": int(_s7.get("count") or 0),
                        "dominant_tier": _dom_tier,
                        "routellm_quality": float(_s7.get("avg_score") or 0.0),
                        "always_large_quality": float(_s3.get("avg_score") or 0.0),
                        "routellm_cost_usd": _s7_cost,
                        "savings_pct": round(_sav_pct, 1),
                    }
                )
            _telemetry.benchmarks.append(
                {
                    **_raw_report,
                    "name": (
                        f"RouteLLM Fabric Benchmark "
                        f"(seed={_raw_report.get('seed', 42)}, "
                        f"split={_raw_report.get('split', 'all')})"
                    ),
                    "systems": _normalized_systems,
                    "categories": _normalized_cats,
                    "judge_human_agreement_pct": float(
                        _raw_report.get("judge_human_agreement_pct") or 0.0
                    ),
                    "id": f"bench_{str(_raw_report.get('config_hash', 'saved'))[:8]}",
                    "created_at": datetime.now(UTC).isoformat(),
                    "status": "completed",
                    "config_version": _config_store.current.policies.version,
                    "env": os.environ.get("ROUTELLM_ENV", "dev"),
                }
            )
    except Exception:
        pass
_auth_enabled = os.environ.get("ROUTELLM_AUTH_ENABLED", "").lower() in ("1", "true", "yes")
_admin_read_deps = [Depends(require_viewer)] if _auth_enabled else None
_admin_write_deps = [Depends(require_admin)] if _auth_enabled else None
_admin_router = build_admin_router(
    config_store=_config_store,
    executor=_executor,
    capability_store=_capability_store,
    telemetry=_telemetry,
    read_dependencies=_admin_read_deps,
    write_dependencies=_admin_write_deps,
)

_tenant_loader: TenantLoader | None = None
_guard: Guard | None = None
if _redis_client is not None or _session_factory is not None:
    _m5_loader = RedisPostgresTenantLoader(
        session_factory=_session_factory,
        redis_client=_redis_client,
    )
    _tenant_loader = _m5_loader
    _budget_guard = RedisBudgetGuard(_redis_client) if _redis_client is not None else None
    _guard = SecurityGuard(budget_guard=_budget_guard, tenant_loader=_m5_loader)

_key_ring = KeyRing.from_env()
_encryptor = TextCipher(_key_ring) if _key_ring.enabled else None
_v1_deps = [Depends(require_api_key)] if _auth_enabled else None

_shutdown_hooks: list[Callable[[], Awaitable[None]]] = [_executor.aclose]
if _redis_client is not None:
    _shutdown_hooks.append(_redis_client.aclose)
if _database_url:
    _shutdown_hooks.append(_engine.dispose)

app = create_app(
    config_dir=_config_dir,
    config_store=_config_store,
    guard=_guard,
    analyzer=_analyzer,
    executor=_executor,
    evaluator=_evaluator,
    capability_store=_capability_store,
    tools=_tools,
    writer=_writer,
    redactor=_analyzer.redactor,
    tenant_loader=_tenant_loader,
    encryptor=_encryptor,
    retain_text_resolver=_retain_text_resolver,
    audit_ledger=_audit_ledger,
    v1_dependencies=_v1_deps,
    admin_write_dependencies=_admin_write_deps,
    telemetry_hook=_telemetry.record,
    on_shutdown=_shutdown_hooks,
    extra_routers=[
        build_mock_control_router(_mock_provider),
        _admin_router,
        auth_router,
        keys_router,
        security_router,
        ledger_router,
    ],
)

app.state.config_store = _config_store
app.state.password_hasher = PasswordHasher() if _auth_enabled else None
if _session_factory is not None:
    app.state.db_session_factory = _session_factory
    app.state.api_key_service = ApiKeyService(_session_factory)
    app.state.audit_ledger = _audit_ledger
if _redis_client is not None:
    app.state.login_rate_limiter = RedisRateLimiter(_redis_client)
if os.environ.get("ROUTELLM_JWT_SECRET"):
    _jwt_cfg = JWTConfig.from_env()
    _refresh_store = RefreshTokenStore(_redis_client) if _redis_client is not None else None
    app.state.jwt_service = JWTService(_jwt_cfg, refresh_store=_refresh_store)
