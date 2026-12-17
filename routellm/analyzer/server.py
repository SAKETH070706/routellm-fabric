"""Standalone M3 FastAPI entrypoint (uvicorn routellm.analyzer.server:app)."""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from routellm.analyzer.api import build_m3_router
from routellm.analyzer.config import M3Settings
from routellm.analyzer.pipeline import M3Pipeline


def _try_build_redis(redis_url: str | None) -> Any:
    if not redis_url:
        return None
    try:
        redis_async = importlib.import_module("redis.asyncio")
        return redis_async.from_url(redis_url, socket_connect_timeout=0.5, socket_timeout=0.5)
    except Exception:
        return None


def create_m3_app(
    settings: M3Settings | None = None,
    pipeline: M3Pipeline | None = None,
) -> FastAPI:
    """Build standalone M3 FastAPI app with Swagger (/docs), /healthz, /metrics, /api/v1/m3/*."""
    cfg = settings or M3Settings.from_env_and_configs()
    redis_client = _try_build_redis(cfg.redis_url) if pipeline is None else None
    pipe = pipeline or M3Pipeline(settings=cfg, redis_client=redis_client)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if redis_client is not None:
                try:
                    await redis_client.aclose()
                except Exception:
                    pass

    app = FastAPI(
        title="RouteLLM Fabric - M3 Intelligence, Tools & Semantic Cache",
        version="1.0.0",
        description=(
            "M3 Prompt Intelligence, Privacy Redaction, Safe Tools, and Exact/Semantic Cache."
        ),
        lifespan=lifespan,
    )
    app.include_router(build_m3_router(pipe))
    app.state.m3_pipeline = pipe

    @app.get("/healthz", tags=["System"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "module": "m3"}

    @app.get("/metrics", tags=["System"])
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_m3_app()
