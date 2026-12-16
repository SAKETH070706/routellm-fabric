"""FastAPI APIRouter for M3 endpoints (/api/v1/m3/*)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from routellm.analyzer.pipeline import M3Pipeline
from routellm.analyzer.schemas import (
    M3AnalyzeRequest,
    M3AnalyzeResponse,
    M3CacheSearchRequest,
    M3CacheSearchResponse,
    M3ClearCacheResponse,
    M3HealthResponse,
    M3ProcessResponse,
)


def _validate_analyze_request(req: M3AnalyzeRequest) -> None:
    has_prompt = bool(req.prompt and req.prompt.strip())
    has_messages = bool(req.messages and any(m.content.strip() for m in req.messages))
    if not has_prompt and not has_messages:
        raise HTTPException(
            status_code=422,
            detail="Either non-empty 'prompt' or 'messages' must be provided.",
        )


def build_m3_router(pipeline: M3Pipeline | None = None) -> APIRouter:
    """Build M3 FastAPI APIRouter mountable in standalone M3 app or M1 gateway."""
    pipe = pipeline or M3Pipeline()
    router = APIRouter(prefix="/api/v1/m3", tags=["M3 Intelligence, Tools & Cache"])

    @router.post("/analyze", response_model=M3AnalyzeResponse)
    async def m3_analyze(body: M3AnalyzeRequest) -> M3AnalyzeResponse:
        _validate_analyze_request(body)
        return await pipe.analyze(body)

    @router.post("/process", response_model=M3ProcessResponse)
    async def m3_process(body: M3AnalyzeRequest) -> M3ProcessResponse:
        _validate_analyze_request(body)
        return await pipe.process(body)

    @router.post("/cache/search", response_model=M3CacheSearchResponse)
    async def m3_cache_search(body: M3CacheSearchRequest) -> M3CacheSearchResponse:
        if not body.prompt.strip():
            raise HTTPException(status_code=422, detail="'prompt' must be non-empty.")
        return await pipe.search_cache(body)

    @router.get("/stats")
    async def m3_stats() -> dict[str, Any]:
        return pipe.stats()

    @router.get("/health", response_model=M3HealthResponse)
    async def m3_health() -> M3HealthResponse:
        return await pipe.health()

    @router.get("/knowledge")
    async def m3_knowledge() -> dict[str, Any]:
        docs = pipe.knowledge_tool.list_documents()
        return {"count": len(docs), "documents": docs}

    @router.delete("/cache", response_model=M3ClearCacheResponse)
    async def m3_clear_cache(
        tenant_id: str | None = Query(default=None, description="Optional tenant filter"),
    ) -> M3ClearCacheResponse:
        return await pipe.clear_cache(tenant_id=tenant_id)

    return router
