"""M5.4c-2 Admin authentication, API-key, security-summary, and audit-ledger APIRouters."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from routellm.db.models import ApiKey, RequestRecord, Tenant, User
from routellm.security.auth import (
    ApiKeyService,
    AuthenticationError,
    AuthorizationError,
    AuthUnavailableError,
    JWTPrincipal,
    JWTService,
    PasswordHasher,
    enforce_tenant_scope,
    require_admin,
    require_jwt,
    require_viewer,
)
from routellm.security.ledger import (
    AuditLedgerService,
    LedgerError,
    LedgerValidationError,
)
from routellm.security.ratelimit import RedisRateLimiter

_DEFAULT_LOGIN_RPM = 20
_DEFAULT_LOGIN_IP_RPM = 60
_DB_TIMEOUT_S = 5.0

auth_router = APIRouter(prefix="/admin", tags=["auth"])
keys_router = APIRouter(prefix="/admin/keys", tags=["keys"])
security_router = APIRouter(prefix="/admin/security", tags=["security"])
ledger_router = APIRouter(prefix="/admin/ledger", tags=["ledger"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=512)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    role: Literal["admin", "viewer"]
    tenant_id: str | None = None


class LogoutResponse(BaseModel):
    ok: bool = True
    detail: str


class CreateKeyRequest(BaseModel):
    role: Literal["client", "admin"] = "client"
    tenant_id: str | None = Field(default=None, min_length=1, max_length=128)


class ApiKeyMetaResponse(BaseModel):
    id: str
    tenant_id: str
    prefix: str
    role: str
    revoked: bool
    last_used_at: datetime | None
    created_at: datetime


class CreatedKeyResponse(BaseModel):
    id: str
    tenant_id: str
    prefix: str
    role: str
    created_at: datetime
    raw_key: str


class ApiKeyListResponse(BaseModel):
    items: list[ApiKeyMetaResponse]
    limit: int
    offset: int


class RevokeKeyResponse(BaseModel):
    id: str
    tenant_id: str
    prefix: str
    revoked: bool


class SecuritySummaryResponse(BaseModel):
    tenant_id: str | None
    security_enabled: bool | None
    total_requests: int
    blocked_requests: int
    status_counts: dict[str, int]
    flag_counts: dict[str, int]
    active_api_keys: int
    revoked_api_keys: int
    budget_burn_usd: float | None = None
    rate_limit_events: int | None = None
    metrics_note: str


class AuditEntryResponse(BaseModel):
    seq: int
    ts: datetime
    actor: str
    event: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


class AuditLedgerListResponse(BaseModel):
    items: list[AuditEntryResponse]
    limit: int
    offset: int


class LedgerVerifyResponse(BaseModel):
    valid: bool
    count: int
    head_hash: str | None
    broken_seq: int | None = None
    reason: str | None = None
    note: str


def _http_err(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    req_id = getattr(request.state, "request_id", "unknown")
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message, "request_id": req_id}},
        headers=headers,
    )


def _get_session_factory(
    request: Request,
) -> Callable[[], AbstractAsyncContextManager[AsyncSession]]:
    sf = getattr(request.app.state, "db_session_factory", None) or getattr(
        request.app.state, "session_factory", None
    )
    if sf is None:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Database session factory is unavailable",
        )
    return sf  # type: ignore[no-any-return]


def _get_jwt_service(request: Request) -> JWTService:
    svc = getattr(request.app.state, "jwt_service", None)
    if svc is None:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="JWT service is unavailable",
        )
    return svc  # type: ignore[no-any-return]


def _get_api_key_service(request: Request) -> ApiKeyService:
    svc = getattr(request.app.state, "api_key_service", None)
    if svc is None:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key service is unavailable",
        )
    return svc  # type: ignore[no-any-return]


def _get_audit_ledger(request: Request) -> AuditLedgerService:
    svc = getattr(request.app.state, "audit_ledger", None)
    if svc is None:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Audit ledger service is unavailable",
        )
    return svc  # type: ignore[no-any-return]


def _get_login_rate_limiter(request: Request) -> RedisRateLimiter:
    limiter = getattr(request.app.state, "login_rate_limiter", None) or getattr(
        request.app.state, "rate_limiter", None
    )
    if limiter is None:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Login rate limiter is unavailable",
        )
    return limiter  # type: ignore[no-any-return]


def _get_password_hasher(request: Request) -> PasswordHasher:
    hasher = getattr(request.app.state, "password_hasher", None)
    if hasher is None:
        hasher = PasswordHasher()
        request.app.state.password_hasher = hasher
    return hasher


async def _append_audit_required(
    request: Request,
    ledger: AuditLedgerService,
    *,
    actor: str,
    event: str,
    payload: dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> None:
    try:
        await ledger.append(
            actor=actor,
            event=event,
            payload=payload,
            tenant_id=tenant_id,
        )
    except LedgerError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Audit ledger persistence failed",
        ) from exc


async def _append_audit_best_effort(
    ledger: AuditLedgerService,
    *,
    actor: str,
    event: str,
    payload: dict[str, Any] | None = None,
    tenant_id: str | None = None,
) -> None:
    try:
        await ledger.append(
            actor=actor,
            event=event,
            payload=payload,
            tenant_id=tenant_id,
        )
    except LedgerError:
        return


@auth_router.post("/login", response_model=TokenResponse)
async def admin_login(body: LoginRequest, request: Request) -> TokenResponse:
    """Authenticate a dashboard user with Argon2id + login rate limit and issue JWTs."""
    session_factory = _get_session_factory(request)
    jwt_svc = _get_jwt_service(request)
    limiter = _get_login_rate_limiter(request)
    ledger = _get_audit_ledger(request)
    hasher = _get_password_hasher(request)

    email = body.email.strip().lower()
    if not email:
        raise _http_err(
            request,
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_REQUEST",
            message="Email must not be empty",
        )

    client_ip = request.client.host if request.client is not None else "unknown"
    login_rpm = int(getattr(request.app.state, "login_rpm_limit", _DEFAULT_LOGIN_RPM))
    default_ip_rpm = max(login_rpm * 3, _DEFAULT_LOGIN_IP_RPM)
    login_ip_rpm = int(getattr(request.app.state, "login_ip_rpm_limit", default_ip_rpm))

    for rl_key, rl_limit in (
        (f"login_ip:{client_ip}", login_ip_rpm),
        (f"login:{client_ip}:{email}", login_rpm),
    ):
        rl = await limiter.check_and_consume(
            rl_key,
            est_tokens=0,
            rpm_limit=rl_limit,
            tpm_limit=1,
        )
        if not rl.allowed:
            if rl.reason == "REDIS_UNAVAILABLE":
                raise _http_err(
                    request,
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    code="UNAVAILABLE",
                    message="Authentication rate limiter unavailable",
                )
            raise _http_err(
                request,
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                code="RATE_LIMIT_EXCEEDED",
                message="Too many login attempts",
                headers={"Retry-After": str(rl.retry_after_s)},
            )

    async def _find_user() -> User | None:
        async with session_factory() as sess:
            stmt = select(User).where(User.email == email)
            return (await sess.execute(stmt)).scalar_one_or_none()

    try:
        user = await asyncio.wait_for(_find_user(), timeout=_DB_TIMEOUT_S)
    except Exception as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Authentication database unavailable",
        ) from exc

    if user is None:
        hasher.dummy_verify(body.password)
        await _append_audit_best_effort(
            ledger,
            actor="anonymous",
            event="auth.login_failed",
            payload={"reason": "invalid_credentials"},
        )
        raise _http_err(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHORIZED",
            message="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not hasher.verify_password(user.password_hash, body.password):
        await _append_audit_best_effort(
            ledger,
            actor=str(user.id),
            event="auth.login_failed",
            payload={"reason": "invalid_credentials"},
            tenant_id=user.tenant_id,
        )
        raise _http_err(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHORIZED",
            message="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.role not in ("admin", "viewer") or (
        user.role == "viewer" and (not user.tenant_id or not user.tenant_id.strip())
    ):
        await _append_audit_best_effort(
            ledger,
            actor=str(user.id),
            event="auth.login_failed",
            payload={"reason": "unsupported_role_or_tenant"},
            tenant_id=user.tenant_id,
        )
        raise _http_err(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="User account is not permitted to sign in",
        )

    role_lit: Literal["admin", "viewer"] = "admin" if user.role == "admin" else "viewer"
    try:
        pair = await jwt_svc.issue_token_pair(
            user_id=str(user.id),
            role=role_lit,
            tenant_id=user.tenant_id,
        )
    except AuthUnavailableError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message=str(exc),
        ) from exc

    await _append_audit_required(
        request,
        ledger,
        actor=str(user.id),
        event="auth.login_ok",
        payload={"role": role_lit},
        tenant_id=user.tenant_id,
    )
    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        token_type=pair.token_type,
        expires_in=pair.expires_in,
        role=role_lit,
        tenant_id=user.tenant_id,
    )


@auth_router.post("/refresh", response_model=TokenResponse)
async def admin_refresh(body: RefreshRequest, request: Request) -> TokenResponse:
    """Atomically rotate a single-use refresh JWT and revoke the family on replay."""
    jwt_svc = _get_jwt_service(request)
    try:
        principal = jwt_svc.verify_refresh_token(body.refresh_token)
        pair = await jwt_svc.refresh_tokens(body.refresh_token)
    except AuthenticationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHORIZED",
            message=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except AuthorizationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message=str(exc),
        ) from exc
    except AuthUnavailableError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message=str(exc),
        ) from exc

    return TokenResponse(
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        token_type=pair.token_type,
        expires_in=pair.expires_in,
        role=principal.role,
        tenant_id=principal.tenant_id,
    )


@auth_router.post("/logout", response_model=LogoutResponse)
async def admin_logout(
    body: LogoutRequest,
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_jwt)],
) -> LogoutResponse:
    """Revoke the caller's refresh-token family (issued access tokens expire naturally)."""
    jwt_svc = _get_jwt_service(request)
    ledger = _get_audit_ledger(request)

    try:
        refresh_principal = jwt_svc.verify_refresh_token(body.refresh_token)
    except AuthenticationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="UNAUTHORIZED",
            message=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if (
        refresh_principal.user_id != principal.user_id
        or refresh_principal.family_id != principal.family_id
    ):
        raise _http_err(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Refresh token does not belong to authenticated session",
        )

    try:
        await jwt_svc.logout(body.refresh_token)
    except AuthUnavailableError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message=str(exc),
        ) from exc

    await _append_audit_required(
        request,
        ledger,
        actor=principal.user_id,
        event="auth.logout",
        payload={"family_id": refresh_principal.family_id},
        tenant_id=principal.tenant_id,
    )
    return LogoutResponse(
        ok=True,
        detail=(
            "Logged out; refresh family revoked. "
            "Issued access tokens remain valid until expiry."
        ),
    )


@keys_router.get("", response_model=ApiKeyListResponse)
async def list_api_keys(
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_viewer)],
    tenant_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> ApiKeyListResponse:
    """List API key metadata (never hashes or secrets), tenant-scoped for viewers."""
    session_factory = _get_session_factory(request)
    try:
        scoped_tenant = enforce_tenant_scope(principal, tenant_id)
    except AuthorizationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message=str(exc),
        ) from exc

    async def _query() -> list[ApiKey]:
        async with session_factory() as sess:
            stmt = select(ApiKey)
            if scoped_tenant is not None:
                stmt = stmt.where(ApiKey.tenant_id == scoped_tenant)
            stmt = stmt.order_by(ApiKey.created_at.desc()).limit(limit).offset(offset)
            return list((await sess.execute(stmt)).scalars().all())

    try:
        rows = await asyncio.wait_for(_query(), timeout=_DB_TIMEOUT_S)
    except Exception as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key query failed",
        ) from exc

    return ApiKeyListResponse(
        items=[
            ApiKeyMetaResponse(
                id=str(r.id),
                tenant_id=r.tenant_id,
                prefix=r.prefix,
                role=r.role,
                revoked=bool(r.revoked),
                last_used_at=r.last_used_at,
                created_at=r.created_at,
            )
            for r in rows
        ],
        limit=limit,
        offset=offset,
    )


@keys_router.post("", response_model=CreatedKeyResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    body: CreateKeyRequest,
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_admin)],
) -> CreatedKeyResponse:
    """Create a new API key (admin only) and return the raw secret once."""
    api_key_svc = _get_api_key_service(request)
    session_factory = _get_session_factory(request)
    ledger = _get_audit_ledger(request)

    if principal.tenant_id is not None:
        if body.tenant_id is not None and body.tenant_id != principal.tenant_id:
            raise _http_err(
                request,
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="Tenant-scoped admin cannot create keys for another tenant",
            )
        target_tenant = principal.tenant_id
    else:
        if not body.tenant_id or not body.tenant_id.strip():
            raise _http_err(
                request,
                status_code=status.HTTP_400_BAD_REQUEST,
                code="INVALID_REQUEST",
                message="tenant_id is required when creating a key as global admin",
            )
        target_tenant = body.tenant_id.strip()

    async def _create_and_audit() -> CreatedKeyResponse:
        async with session_factory() as sess:
            try:
                stmt = select(Tenant.id).where(Tenant.id == target_tenant)
                exists = (await sess.execute(stmt)).scalar_one_or_none() is not None
                if not exists:
                    raise _http_err(
                        request,
                        status_code=status.HTTP_404_NOT_FOUND,
                        code="NOT_FOUND",
                        message="Target tenant not found",
                    )

                created = await api_key_svc.create_key(
                    tenant_id=target_tenant,
                    role=body.role,
                    session=sess,
                )
                await ledger.append(
                    actor=principal.user_id,
                    event="api_key.created",
                    payload={
                        "key_id": str(created.id),
                        "prefix": created.prefix,
                        "role": created.role,
                    },
                    tenant_id=created.tenant_id,
                    session=sess,
                )
                await sess.commit()
                return CreatedKeyResponse(
                    id=str(created.id),
                    tenant_id=created.tenant_id,
                    prefix=created.prefix,
                    role=created.role,
                    created_at=created.created_at,
                    raw_key=created.raw_key,
                )
            except Exception:
                await sess.rollback()
                raise

    try:
        return await asyncio.wait_for(_create_and_audit(), timeout=_DB_TIMEOUT_S)
    except HTTPException:
        raise
    except (AuthUnavailableError, LedgerError) as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key creation or audit persistence failed",
        ) from exc
    except Exception as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key creation failed",
        ) from exc


@keys_router.post("/{key_id}/revoke", response_model=RevokeKeyResponse)
async def revoke_api_key(
    key_id: uuid.UUID,
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_admin)],
) -> RevokeKeyResponse:
    """Revoke an API key (admin only) and record an audit event."""
    api_key_svc = _get_api_key_service(request)
    session_factory = _get_session_factory(request)
    ledger = _get_audit_ledger(request)

    async def _revoke_and_audit() -> RevokeKeyResponse:
        async with session_factory() as sess:
            try:
                stmt = select(ApiKey).where(ApiKey.id == key_id)
                existing = (await sess.execute(stmt)).scalar_one_or_none()
                if existing is None:
                    raise _http_err(
                        request,
                        status_code=status.HTTP_404_NOT_FOUND,
                        code="NOT_FOUND",
                        message="API key not found",
                    )

                if principal.tenant_id is not None and existing.tenant_id != principal.tenant_id:
                    raise _http_err(
                        request,
                        status_code=status.HTTP_403_FORBIDDEN,
                        code="FORBIDDEN",
                        message="Cannot revoke API key belonging to another tenant",
                    )

                revoked = await api_key_svc.revoke_key(key_id, session=sess)
                if not revoked:
                    raise _http_err(
                        request,
                        status_code=status.HTTP_404_NOT_FOUND,
                        code="NOT_FOUND",
                        message="API key not found",
                    )

                await ledger.append(
                    actor=principal.user_id,
                    event="api_key.revoked",
                    payload={"key_id": str(key_id), "prefix": existing.prefix},
                    tenant_id=existing.tenant_id,
                    session=sess,
                )
                await sess.commit()
                return RevokeKeyResponse(
                    id=str(key_id),
                    tenant_id=existing.tenant_id,
                    prefix=existing.prefix,
                    revoked=True,
                )
            except Exception:
                await sess.rollback()
                raise

    try:
        return await asyncio.wait_for(_revoke_and_audit(), timeout=_DB_TIMEOUT_S)
    except HTTPException:
        raise
    except (AuthUnavailableError, LedgerError) as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key revocation or audit persistence failed",
        ) from exc
    except Exception as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="API key revocation failed",
        ) from exc


@security_router.get("/summary", response_model=SecuritySummaryResponse)
async def security_summary(
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_viewer)],
    tenant_id: str | None = None,
) -> SecuritySummaryResponse:
    """Return a sanitized, tenant-scoped security summary using available DB/config state."""
    session_factory = _get_session_factory(request)
    try:
        scoped_tenant = enforce_tenant_scope(principal, tenant_id)
    except AuthorizationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message=str(exc),
        ) from exc

    security_enabled: bool | None = None
    cfg_store = getattr(request.app.state, "config_store", None)
    if cfg_store is not None:
        try:
            security_enabled = bool(cfg_store.current.policies.security.enabled)
        except Exception:
            security_enabled = None

    async def _collect() -> tuple[dict[str, int], dict[str, int], int, int]:
        async with session_factory() as sess:
            req_stmt = select(RequestRecord.status, func.count()).group_by(RequestRecord.status)
            if scoped_tenant is not None:
                req_stmt = req_stmt.where(RequestRecord.tenant_id == scoped_tenant)
            status_rows = (await sess.execute(req_stmt)).all()
            status_counts = {str(st): int(cnt) for st, cnt in status_rows}

            flags_stmt = select(RequestRecord.flags)
            if scoped_tenant is not None:
                flags_stmt = flags_stmt.where(RequestRecord.tenant_id == scoped_tenant)
            flags_stmt = flags_stmt.order_by(RequestRecord.created_at.desc()).limit(1000)
            flag_rows = (await sess.execute(flags_stmt)).scalars().all()
            flag_counts: dict[str, int] = {}
            for flag_list in flag_rows:
                if isinstance(flag_list, list):
                    for fl in flag_list:
                        key = str(fl)
                        flag_counts[key] = flag_counts.get(key, 0) + 1

            key_stmt = select(ApiKey.revoked, func.count()).group_by(ApiKey.revoked)
            if scoped_tenant is not None:
                key_stmt = key_stmt.where(ApiKey.tenant_id == scoped_tenant)
            key_rows = (await sess.execute(key_stmt)).all()
            active_keys = 0
            revoked_keys = 0
            for is_rev, cnt in key_rows:
                if bool(is_rev):
                    revoked_keys += int(cnt)
                else:
                    active_keys += int(cnt)
            return status_counts, flag_counts, active_keys, revoked_keys

    try:
        status_counts, flag_counts, active_keys, revoked_keys = await asyncio.wait_for(
            _collect(), timeout=_DB_TIMEOUT_S
        )
    except Exception as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Security summary query failed",
        ) from exc

    total_requests = sum(status_counts.values())
    blocked_requests = status_counts.get("blocked", 0)
    return SecuritySummaryResponse(
        tenant_id=scoped_tenant,
        security_enabled=security_enabled,
        total_requests=total_requests,
        blocked_requests=blocked_requests,
        status_counts=status_counts,
        flag_counts=flag_counts,
        active_api_keys=active_keys,
        revoked_api_keys=revoked_keys,
        budget_burn_usd=None,
        rate_limit_events=None,
        metrics_note=(
            "Live Redis budget and rate-limit counters are exported via /metrics "
            "and omitted when not directly queried."
        ),
    )


@ledger_router.get("", response_model=AuditLedgerListResponse)
async def list_audit_ledger(
    request: Request,
    _principal: Annotated[JWTPrincipal, Depends(require_admin)],
    event: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> AuditLedgerListResponse:
    """Query sanitized audit-ledger entries newest-first (admin only)."""
    ledger = _get_audit_ledger(request)
    try:
        entries = await ledger.query(event=event, limit=limit, offset=offset)
    except LedgerValidationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_REQUEST",
            message=str(exc),
        ) from exc
    except LedgerError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Audit ledger query failed",
        ) from exc

    return AuditLedgerListResponse(
        items=[
            AuditEntryResponse(
                seq=e.seq,
                ts=e.ts,
                actor=e.actor,
                event=e.event,
                payload=e.payload,
                prev_hash=e.prev_hash,
                hash=e.hash,
            )
            for e in entries
        ],
        limit=limit,
        offset=offset,
    )


@ledger_router.get("/verify", response_model=LedgerVerifyResponse)
async def verify_audit_ledger(
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_admin)],
    batch_size: int = Query(default=500, ge=1, le=5000),
) -> LedgerVerifyResponse:
    """Recompute and verify the audit-ledger SHA-256 hash chain (admin only)."""
    ledger = _get_audit_ledger(request)
    try:
        result = await ledger.verify_chain(batch_size=batch_size)
    except LedgerValidationError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_REQUEST",
            message=str(exc),
        ) from exc
    except LedgerError as exc:
        raise _http_err(
            request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="UNAVAILABLE",
            message="Audit ledger verification failed",
        ) from exc

    await _append_audit_required(
        request,
        ledger,
        actor=principal.user_id,
        event="ledger.verified",
        payload={
            "valid": result.valid,
            "count": result.count,
            "head_hash": result.head_hash,
            "broken_seq": result.broken_seq,
            "reason": result.reason,
        },
        tenant_id=principal.tenant_id,
    )
    return LedgerVerifyResponse(
        valid=result.valid,
        count=result.count,
        head_hash=result.head_hash,
        broken_seq=result.broken_seq,
        reason=result.reason,
        note=(
            "Hash-chain verification reflects the ledger snapshot before this verification "
            "event was appended; appending ledger.verified advances count and head_hash for "
            "subsequent calls. Hash chaining detects modified, reordered, and non-tail deleted "
            "rows; tail deletion or table truncation requires DB-level triggers and an external "
            "checkpoint."
        ),
    )
