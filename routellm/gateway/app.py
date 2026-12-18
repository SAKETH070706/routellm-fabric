"""FastAPI gateway application (Section 10.1 & 10.2 of docs/BLUEPRINT.md)."""

from __future__ import annotations

import importlib
import io
import ipaddress
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Protocol, runtime_checkable
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from pydantic import BaseModel, Field

from routellm.contracts.models import (
    Analyzer,
    CapabilityStore,
    ErrorCode,
    Evaluator,
    Executor,
    Guard,
    Message,
    PolicyProfile,
    RouteRequest,
    Tool,
)
from routellm.db.writer import AsyncBatchedWriter
from routellm.gateway.config import ConfigStore, ValidationError
from routellm.gateway.orchestrator import (
    AuditLogger,
    Orchestrator,
    OrchestratorError,
    Redactor,
    TextEncryptor,
)
from routellm.gateway.tenant_loader import DefaultTenantLoader, TenantLoader
from routellm.router.engine import PolicyRouter
from routellm.stubs import (
    StubAnalyzer,
    StubCapabilityStore,
    StubEvaluator,
    StubExecutor,
    StubGuard,
)

REQUEST_COUNTER = Counter(
    "routellm_gateway_requests_total",
    "Total gateway requests",
    ["endpoint", "status"],
)
GATEWAY_LATENCY_MS = Histogram(
    "routellm_gateway_latency_ms",
    "Gateway request latency in milliseconds",
    ["endpoint"],
    buckets=[10, 25, 50, 75, 150, 300, 600, 1200, 2000, 5000],
)

_ERROR_STATUS_MAP: dict[str, int] = {
    ErrorCode.INJECTION_BLOCKED.value: 400,
    ErrorCode.ABUSE_BLOCKED.value: 400,
    "STREAM_UNSUPPORTED": 400,
    ErrorCode.PRIVACY_BLOCKED.value: 422,
    ErrorCode.NO_CAPABLE_MODEL.value: 422,
    ErrorCode.RATE_LIMIT_EXCEEDED.value: 429,
    ErrorCode.BUDGET_EXHAUSTED.value: 402,
    ErrorCode.UNAVAILABLE.value: 503,
}


class ChatCompletionRequest(BaseModel):
    model: str = "auto"
    messages: list[Message]
    max_tokens: int = Field(512, ge=1, le=4096)
    stream: bool = False
    allow_tools: bool = True
    tools: list[str] | None = None
    document_ids: list[str] | None = None
    images: list[str] | None = None


class FeedbackRequest(BaseModel):
    request_id: str
    thumbs_up: bool


@runtime_checkable
class _KnowledgeStore(Protocol):
    """Optional knowledge-base management interface implemented by KnowledgeSearchTool."""

    def list_documents(self) -> list[dict[str, Any]]: ...
    def add_document(self, source_id: str, text: str) -> dict[str, Any]: ...
    def remove_document(self, source_id: str) -> bool: ...


_MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_TEXT_UPLOAD_EXTS = {".txt", ".md", ".csv", ".json", ".py", ".yaml", ".yml", ".log"}


def _extract_upload_text(filename: str, raw: bytes) -> str:
    """Extract searchable UTF-8 text from an uploaded PDF or text document."""
    if len(raw) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=400,
            detail=f"File '{filename}' exceeds the 20 MB upload limit.",
        )

    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        try:
            pypdf = importlib.import_module("pypdf")
            reader = pypdf.PdfReader(io.BytesIO(raw))
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Unable to read PDF '{filename}': {exc}",
            ) from exc

        pages: list[str] = []
        for idx, page in enumerate(reader.pages, start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                pages.append(f"[Page {idx}] {page_text}")
        extracted = "\n\n".join(pages).strip()
        if not extracted:
            raise HTTPException(
                status_code=400,
                detail=f"No selectable text found in PDF '{filename}'.",
            )
        return extracted

    if ext in _TEXT_UPLOAD_EXTS:
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            raise HTTPException(
                status_code=400,
                detail=f"Uploaded file '{filename}' is empty.",
            )
        return text

    raise HTTPException(
        status_code=400,
        detail=(
            f"Unsupported file type '{ext or 'unknown'}'. "
            "Upload a .pdf, .txt, .md, .csv, or .json file."
        ),
    )


def _build_route_metadata(body: ChatCompletionRequest) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    forced = list(body.tools) if body.tools else []
    if body.document_ids:
        meta["document_ids"] = body.document_ids
        if "kb_retrieval" not in forced:
            forced.append("kb_retrieval")
    if forced:
        meta["force_tools"] = forced
    return meta


def _parse_profile(model_name: str) -> PolicyProfile:
    if model_name.startswith("auto:"):
        suffix = model_name.split(":", 1)[1]
        try:
            return PolicyProfile(suffix)
        except ValueError:
            return PolicyProfile.BALANCED
    return PolicyProfile.BALANCED


def _is_safe_public_image_url(url: str) -> bool:
    """Verify http(s) URL does not target loopback, private, link-local, or local hostnames."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip("[]")
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global and not (
            ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
        )
    except ValueError:
        return True


def _filter_safe_images(images: Sequence[str] | None) -> list[str]:
    """Allow base64 data:image URIs or public http(s) URLs (blocking SSRF targets)."""
    safe: list[str] = []
    for raw in images or ():
        if not isinstance(raw, str):
            continue
        url = raw.strip()
        if not url:
            continue
        if url.startswith("data:image/") or _is_safe_public_image_url(url):
            safe.append(url)
    return safe


def _sanitize_client_messages(
    messages: list[Message], images: list[str] | None = None
) -> list[Message]:
    """Downgrade client-supplied system/tool roles to user and attach safe vision images."""
    sanitized = [
        Message(
            role="user" if m.role in ("system", "tool") else m.role,
            content=m.content,
            images=_filter_safe_images(m.images),
        )
        for m in messages
    ]
    valid_images = _filter_safe_images(images)
    if valid_images:
        for idx in range(len(sanitized) - 1, -1, -1):
            if sanitized[idx].role == "user":
                merged = [*sanitized[idx].images, *valid_images]
                sanitized[idx] = sanitized[idx].model_copy(update={"images": merged})
                break
    return sanitized


def create_app(
    config_dir: Path | str = Path("config"),
    guard: Guard | None = None,
    analyzer: Analyzer | None = None,
    executor: Executor | None = None,
    evaluator: Evaluator | None = None,
    capability_store: CapabilityStore | None = None,
    tools: dict[str, Tool] | None = None,
    writer: AsyncBatchedWriter | None = None,
    redactor: Redactor | None = None,
    tenant_loader: TenantLoader | None = None,
    extra_routers: Sequence[APIRouter] | None = None,
    config_store: ConfigStore | None = None,
    encryptor: TextEncryptor | None = None,
    retain_text_resolver: Callable[[str], Awaitable[bool]] | None = None,
    audit_ledger: AuditLogger | None = None,
    v1_dependencies: Sequence[Any] | None = None,
    admin_write_dependencies: Sequence[Any] | None = None,
    telemetry_hook: Callable[[dict[str, Any], dict[str, Any] | None], None] | None = None,
    on_shutdown: Sequence[Callable[[], Awaitable[None]]] | None = None,
) -> FastAPI:
    """Build the FastAPI gateway app with real or stub module implementations."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if writer is not None:
            writer.start()
        try:
            yield
        finally:
            if writer is not None:
                await writer.shutdown()
            if on_shutdown:
                for hook in on_shutdown:
                    await hook()

    app = FastAPI(title="RouteLLM Fabric", version="0.1.0", lifespan=lifespan)
    cors_origins = [
        o.strip()
        for o in os.environ.get(
            "ROUTELLM_CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
        ).split(",")
        if o.strip()
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    cfg_store = config_store or ConfigStore(config_dir)

    g = guard or StubGuard()
    a = analyzer or StubAnalyzer()
    e = executor or StubExecutor()
    ev = evaluator or StubEvaluator()
    cap = capability_store or StubCapabilityStore()
    t_loader: TenantLoader = tenant_loader or DefaultTenantLoader()
    router = PolicyRouter(config_store=cfg_store, capability_store=cap, executor=e)
    orchestrator = Orchestrator(
        config_store=cfg_store,
        guard=g,
        analyzer=a,
        router=router,
        executor=e,
        evaluator=ev,
        capability_store=cap,
        tools=tools,
        writer=writer,
        redactor=redactor,
        encryptor=encryptor,
        retain_text_resolver=retain_text_resolver,
        audit_ledger=audit_ledger,
        telemetry_hook=telemetry_hook,
    )
    v1_deps = list(v1_dependencies) if v1_dependencies else []
    admin_write_deps = list(admin_write_dependencies) if admin_write_dependencies else []

    if extra_routers:
        for extra_router in extra_routers:
            app.include_router(extra_router)

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next: Any) -> Response:
        req_id = request.headers.get("X-Request-Id") or f"req_{uuid.uuid4().hex[:12]}"
        request.state.request_id = req_id
        response: Response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        return response

    @app.exception_handler(OrchestratorError)
    async def orchestrator_error_handler(
        request: Request, exc: OrchestratorError
    ) -> JSONResponse:
        code_str = exc.code.value if isinstance(exc.code, ErrorCode) else str(exc.code)
        status_code = _ERROR_STATUS_MAP.get(code_str, 500)
        return JSONResponse(
            status_code=status_code,
            content={
                "error": {
                    "code": code_str,
                    "message": exc.message,
                    "request_id": exc.request_id,
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        req_id = getattr(request.state, "request_id", "req_unknown")
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            code_str = str(exc.detail["code"])
            message = str(exc.detail.get("message", exc.detail))
        else:
            code_str = f"HTTP_{exc.status_code}"
            message = str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            headers=dict(exc.headers) if exc.headers else None,
            content={
                "detail": exc.detail,
                "error": {
                    "code": code_str,
                    "message": message,
                    "request_id": req_id,
                },
            },
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/v1/models", dependencies=v1_deps)
    async def list_models() -> dict[str, Any]:
        models = [
            {"id": m.id, "tier": m.tier, "locality": m.locality, "enabled": m.enabled}
            for m in cfg_store.current.models.models
        ]
        return {"object": "list", "data": models}

    @app.post("/v1/chat/completions", dependencies=v1_deps)
    async def chat_completions(
        body: ChatCompletionRequest,
        request: Request,
        x_routellm_deadline_ms: int | None = Header(default=None),
    ) -> dict[str, Any]:
        req_id: str = request.state.request_id
        if body.stream:
            raise OrchestratorError(
                "STREAM_UNSUPPORTED", "Streaming is not supported in MVP", req_id
            )

        tenant_id: str = getattr(request.state, "tenant_id", "tenant_default")
        route_req = RouteRequest(
            request_id=req_id,
            tenant_id=tenant_id,
            messages=_sanitize_client_messages(body.messages, body.images),
            profile=_parse_profile(body.model),
            max_output_tokens=body.max_tokens,
            deadline_ms=x_routellm_deadline_ms,
            allow_tools=body.allow_tools,
            metadata=_build_route_metadata(body),
        )
        tenant = await t_loader.load(tenant_id)
        resp = await orchestrator.handle(route_req, tenant)
        REQUEST_COUNTER.labels(endpoint="/v1/chat/completions", status="ok").inc()
        GATEWAY_LATENCY_MS.labels(endpoint="/v1/chat/completions").observe(resp.meta.latency_ms)
        return {
            "id": resp.request_id,
            "object": "chat.completion",
            "model": resp.meta.model_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": resp.text},
                    "finish_reason": "stop",
                }
            ],
            "x_routellm": resp.meta.model_dump(),
        }

    @app.post("/v1/route/explain", dependencies=v1_deps)
    async def route_explain(body: ChatCompletionRequest, request: Request) -> dict[str, Any]:
        req_id: str = request.state.request_id
        tenant_id: str = getattr(request.state, "tenant_id", "tenant_default")
        route_req = RouteRequest(
            request_id=req_id,
            tenant_id=tenant_id,
            messages=_sanitize_client_messages(body.messages, body.images),
            profile=_parse_profile(body.model),
            max_output_tokens=body.max_tokens,
            deadline_ms=None,
            allow_tools=body.allow_tools,
            metadata=_build_route_metadata(body),
        )
        tenant = await t_loader.load(tenant_id)
        analysis, decision = await orchestrator.explain(route_req, tenant)
        return {
            "request_id": req_id,
            "analysis": analysis.model_dump(),
            "decision": decision.model_dump(),
        }

    @app.get("/v1/knowledge/documents", dependencies=v1_deps)
    async def list_knowledge_documents() -> dict[str, Any]:
        kb_tool = tools.get("kb_retrieval") if tools else None
        if not isinstance(kb_tool, _KnowledgeStore):
            return {"documents": []}
        return {"documents": kb_tool.list_documents()}

    @app.post("/v1/knowledge/upload", dependencies=v1_deps)
    async def upload_knowledge_documents(
        files: Annotated[list[UploadFile], File()],
    ) -> dict[str, Any]:
        kb_tool = tools.get("kb_retrieval") if tools else None
        if not isinstance(kb_tool, _KnowledgeStore):
            raise HTTPException(
                status_code=503,
                detail="Knowledge base retrieval tool is not enabled.",
            )
        uploaded: list[dict[str, Any]] = []
        for upload in files:
            filename = Path(upload.filename or "document.pdf").name
            if upload.size is not None and upload.size > _MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=400,
                    detail=f"File '{filename}' exceeds the 20 MB upload limit.",
                )
            raw = await upload.read()
            text = _extract_upload_text(filename, raw)
            doc_info = kb_tool.add_document(filename, text)
            uploaded.append(doc_info)
        return {"uploaded": uploaded, "documents": kb_tool.list_documents()}

    @app.delete("/v1/knowledge/documents/{source_id:path}", dependencies=v1_deps)
    async def delete_knowledge_document(source_id: str) -> dict[str, Any]:
        kb_tool = tools.get("kb_retrieval") if tools else None
        if not isinstance(kb_tool, _KnowledgeStore):
            raise HTTPException(
                status_code=503,
                detail="Knowledge base retrieval tool is not enabled.",
            )
        removed = kb_tool.remove_document(source_id)
        if not removed:
            raise HTTPException(
                status_code=404,
                detail=f"Uploaded document '{source_id}' not found.",
            )
        return {"removed": source_id, "documents": kb_tool.list_documents()}

    @app.post("/v1/feedback", dependencies=v1_deps)
    async def feedback(body: FeedbackRequest) -> dict[str, Any]:
        return {"ok": True, "request_id": body.request_id, "thumbs_up": body.thumbs_up}

    @app.post("/admin/config/reload", dependencies=admin_write_deps)
    async def reload_config(request: Request) -> JSONResponse:
        req_id: str = request.state.request_id
        try:
            new_cfg = cfg_store.reload()
        except (ValidationError, ValueError, FileNotFoundError) as exc:
            return JSONResponse(
                status_code=422,
                content={
                    "error": {
                        "code": "INVALID_CONFIG",
                        "message": str(exc),
                        "request_id": req_id,
                    }
                },
            )
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "policy_version": new_cfg.policies.version,
                "models_version": new_cfg.models.version,
            },
        )

    return app
