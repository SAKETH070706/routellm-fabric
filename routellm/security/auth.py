"""M5.4c-1 Authentication core: API keys, Argon2 passwords, HS256 JWT, and RBAC."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import uuid
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

import jwt
from argon2 import PasswordHasher as _Argon2Hasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, Header, HTTPException, Request, status
from prometheus_client import Counter
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from routellm.db.models import ApiKey
from routellm.security.budget import encode_key_component

logger = logging.getLogger("routellm.security.auth")

AUTH_EVENTS = Counter(
    "routellm_security_auth_events_total",
    "Total authentication and authorization events by type and outcome",
    ["kind", "outcome"],
)

JWT_ALGORITHM = "HS256"
MIN_JWT_SECRET_BYTES = 32
DEFAULT_ACCESS_TTL_S = 900
DEFAULT_REFRESH_TTL_S = 604_800
DEFAULT_JWT_ISSUER = "routellm-fabric"
DEFAULT_JWT_AUDIENCE = "routellm-admin"

ENV_JWT_SECRET = "ROUTELLM_JWT_SECRET"
ENV_JWT_ISSUER = "ROUTELLM_JWT_ISSUER"
ENV_JWT_AUDIENCE = "ROUTELLM_JWT_AUDIENCE"
ENV_ACCESS_TTL_S = "ROUTELLM_ACCESS_TTL_S"
ENV_REFRESH_TTL_S = "ROUTELLM_REFRESH_TTL_S"

_API_KEY_PREFIX_TAG = "rlf"
_API_KEY_PREFIX_HEX_LEN = 12
_API_KEY_SECRET_BYTES = 32
_DEFAULT_LAST_USED_INTERVAL_S = 60.0
_MAX_PREFIX_CANDIDATES = 100
_VALID_KEY_ROLES: frozenset[str] = frozenset({"client", "admin"})
_VALID_USER_ROLES: frozenset[str] = frozenset({"admin", "viewer"})
_VALID_TOKEN_TYPES: frozenset[str] = frozenset({"access", "refresh"})

# Atomic refresh-token family registration with TTL.
_LUA_REGISTER_REFRESH = """
-- KEYS: [1:family_key]
-- ARGV: [1:current_jti, 2:user_id, 3:ttl_s]
redis.call("HSET", KEYS[1], "current_jti", ARGV[1], "revoked", "0", "sub", ARGV[2])
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[3]))
return 1
"""

# Atomic refresh-token family revocation with TTL.
_LUA_REVOKE_REFRESH = """
-- KEYS: [1:family_key]
-- ARGV: [1:ttl_s]
redis.call("HSET", KEYS[1], "revoked", "1")
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
return 1
"""

# Atomic refresh-token family rotation and replay detection.
_LUA_ROTATE_REFRESH = """
-- KEYS: [1:family_key]
-- ARGV: [1:presented_jti, 2:new_jti, 3:ttl_s]
if redis.call("EXISTS", KEYS[1]) == 0 then
    return {"ERR", "UNKNOWN_FAMILY"}
end
local revoked = redis.call("HGET", KEYS[1], "revoked")
if revoked == "1" then
    return {"ERR", "FAMILY_REVOKED"}
end
local current_jti = redis.call("HGET", KEYS[1], "current_jti")
local sub = redis.call("HGET", KEYS[1], "sub")
if current_jti == false or sub == false then
    return {"ERR", "CORRUPTED_STATE"}
end
if current_jti ~= ARGV[1] then
    redis.call("HSET", KEYS[1], "revoked", "1")
    redis.call("EXPIRE", KEYS[1], tonumber(ARGV[3]))
    return {"ERR", "REPLAY_DETECTED"}
end
redis.call("HSET", KEYS[1], "current_jti", ARGV[2])
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[3]))
return {"OK", tostring(sub)}
"""


class AuthError(RuntimeError):
    """Base exception for authentication and authorization failures."""


class AuthConfigError(AuthError, ValueError):
    """Raised when authentication configuration is missing or invalid."""


class AuthenticationError(AuthError):
    """Raised when credentials are missing, invalid, expired, or revoked."""


class AuthorizationError(AuthError):
    """Raised when an authenticated principal lacks required permissions."""


class AuthUnavailableError(AuthError):
    """Raised when an authoritative auth dependency (DB/Redis) is unavailable."""


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Authenticated API-key context attached to gateway requests."""

    key_id: uuid.UUID
    tenant_id: str
    prefix: str
    role: str


@dataclass(frozen=True, slots=True)
class CreatedApiKey:
    """One-time API key creation payload containing the raw secret."""

    id: uuid.UUID
    tenant_id: str
    prefix: str
    role: str
    created_at: datetime
    raw_key: str


@dataclass(frozen=True, slots=True)
class JWTConfig:
    """Validated configuration for HS256 JWT issuance and verification."""

    secret: str
    issuer: str = DEFAULT_JWT_ISSUER
    audience: str = DEFAULT_JWT_AUDIENCE
    access_ttl_s: int = DEFAULT_ACCESS_TTL_S
    refresh_ttl_s: int = DEFAULT_REFRESH_TTL_S

    def __post_init__(self) -> None:
        if (
            not isinstance(self.secret, str)
            or len(self.secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES
        ):
            raise AuthConfigError(
                f"JWT secret must be at least {MIN_JWT_SECRET_BYTES} UTF-8 bytes"
            )
        if not isinstance(self.issuer, str) or not self.issuer.strip():
            raise AuthConfigError("JWT issuer must be a non-empty string")
        if not isinstance(self.audience, str) or not self.audience.strip():
            raise AuthConfigError("JWT audience must be a non-empty string")
        if (
            isinstance(self.access_ttl_s, bool)
            or not isinstance(self.access_ttl_s, int)
            or self.access_ttl_s < 1
        ):
            raise AuthConfigError("access_ttl_s must be a positive integer")
        if (
            isinstance(self.refresh_ttl_s, bool)
            or not isinstance(self.refresh_ttl_s, int)
            or self.refresh_ttl_s < self.access_ttl_s
        ):
            raise AuthConfigError("refresh_ttl_s must be an integer >= access_ttl_s")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> JWTConfig:
        """Load and validate JWT configuration from environment variables."""
        env = os.environ if environ is None else environ
        secret = env.get(ENV_JWT_SECRET, "")
        issuer = env.get(ENV_JWT_ISSUER, DEFAULT_JWT_ISSUER).strip()
        audience = env.get(ENV_JWT_AUDIENCE, DEFAULT_JWT_AUDIENCE).strip()

        def _parse_int(var_name: str, default: int) -> int:
            raw = env.get(var_name)
            if raw is None or not raw.strip():
                return default
            try:
                return int(raw.strip())
            except ValueError:
                raise AuthConfigError(f"{var_name} must be an integer") from None

        access_ttl_s = _parse_int(ENV_ACCESS_TTL_S, DEFAULT_ACCESS_TTL_S)
        refresh_ttl_s = _parse_int(ENV_REFRESH_TTL_S, DEFAULT_REFRESH_TTL_S)
        return cls(
            secret=secret,
            issuer=issuer,
            audience=audience,
            access_ttl_s=access_ttl_s,
            refresh_ttl_s=refresh_ttl_s,
        )


@dataclass(frozen=True, slots=True)
class JWTPrincipal:
    """Verified dashboard user claims extracted from an HS256 JWT."""

    user_id: str
    role: Literal["admin", "viewer"]
    tenant_id: str | None
    jti: str
    family_id: str
    token_type: Literal["access", "refresh"]


@dataclass(frozen=True, slots=True)
class TokenPair:
    """Access + refresh JWT pair issued on login or refresh rotation."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = DEFAULT_ACCESS_TTL_S


class PasswordHasher:
    """Argon2id password hashing and constant-time verification."""

    def __init__(self) -> None:
        self._hasher = _Argon2Hasher()
        # Pre-compute a dummy hash once for timing-equalization on unknown users.
        self._dummy_hash = self._hasher.hash("routellm-dummy-timing-password")

    def hash_password(self, password: str) -> str:
        """Hash a non-empty plaintext password with Argon2id."""
        if not isinstance(password, str) or not password:
            raise AuthConfigError("Password must be a non-empty string")
        return self._hasher.hash(password)

    def verify_password(self, password_hash: str, password: str) -> bool:
        """Verify plaintext password against an Argon2 hash, failing safely on malformed input."""
        if (
            not isinstance(password_hash, str)
            or not password_hash
            or not isinstance(password, str)
            or not password
        ):
            return False
        try:
            return bool(self._hasher.verify(password_hash, password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def dummy_verify(self, password: str = "invalid-attempt") -> None:
        """Execute an Argon2 verification against a dummy hash to reduce timing side-channels."""
        candidate = password if isinstance(password, str) and password else "invalid-attempt"
        try:
            self._hasher.verify(self._dummy_hash, candidate)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return


def _sha256_hex(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _parse_raw_api_key(raw_key: str) -> tuple[str, str]:
    if not isinstance(raw_key, str) or not raw_key:
        raise AuthenticationError("Missing API key")
    parts = raw_key.split("_", 2)
    if len(parts) != 3 or parts[0] != _API_KEY_PREFIX_TAG:
        raise AuthenticationError("Malformed API key")
    _, prefix, secret = parts
    if not prefix or len(prefix) != _API_KEY_PREFIX_HEX_LEN or not secret or len(secret) < 32:
        raise AuthenticationError("Malformed API key")
    return prefix, secret


class ApiKeyService:
    """API-key issuance, SHA-256 verification, and authoritative PostgreSQL revocation."""

    def __init__(
        self,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
        *,
        last_used_interval_s: float = _DEFAULT_LAST_USED_INTERVAL_S,
        db_timeout_s: float = 5.0,
    ) -> None:
        self._session_factory = session_factory
        self._last_used_interval_s = float(last_used_interval_s)
        self._db_timeout_s = float(db_timeout_s)

    async def create_key(
        self,
        *,
        tenant_id: str,
        role: str = "client",
        session: AsyncSession | None = None,
    ) -> CreatedApiKey:
        """Create and persist a new API key, returning the raw secret once."""
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise AuthConfigError("tenant_id must be a non-empty string")
        if role not in _VALID_KEY_ROLES:
            raise AuthConfigError("role must be 'client' or 'admin'")

        prefix = secrets.token_hex(_API_KEY_PREFIX_HEX_LEN // 2)
        secret = secrets.token_urlsafe(_API_KEY_SECRET_BYTES)
        raw_key = f"{_API_KEY_PREFIX_TAG}_{prefix}_{secret}"
        key_hash = _sha256_hex(raw_key)

        async def _insert_in_session(sess: AsyncSession) -> CreatedApiKey:
            record = ApiKey(
                tenant_id=tenant_id,
                prefix=prefix,
                key_hash=key_hash,
                role=role,
                revoked=False,
            )
            sess.add(record)
            await sess.flush()
            await sess.refresh(record)
            return CreatedApiKey(
                id=record.id,
                tenant_id=record.tenant_id,
                prefix=record.prefix,
                role=record.role,
                created_at=record.created_at,
                raw_key=raw_key,
            )

        if session is not None:
            try:
                created = await asyncio.wait_for(
                    _insert_in_session(session), timeout=self._db_timeout_s
                )
            except TimeoutError as exc:
                raise AuthUnavailableError("API key creation timed out") from exc
            except Exception as exc:
                raise AuthUnavailableError("API key creation failed") from exc
            AUTH_EVENTS.labels(kind="api_key_create", outcome="ok").inc()
            return created

        async def _insert() -> CreatedApiKey:
            async with self._session_factory() as sess:
                created_row = await _insert_in_session(sess)
                await sess.commit()
                return created_row

        try:
            created = await asyncio.wait_for(_insert(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            raise AuthUnavailableError("API key creation timed out") from exc
        except Exception as exc:
            raise AuthUnavailableError("API key creation failed") from exc

        AUTH_EVENTS.labels(kind="api_key_create", outcome="ok").inc()
        return created

    async def revoke_key(
        self,
        key_id: uuid.UUID,
        *,
        session: AsyncSession | None = None,
    ) -> bool:
        """Revoke an API key in PostgreSQL."""

        async def _revoke_in_session(sess: AsyncSession) -> bool:
            stmt = select(ApiKey).where(ApiKey.id == key_id)
            row = (await sess.execute(stmt)).scalar_one_or_none()
            if row is None:
                return False
            row.revoked = True
            await sess.flush()
            return True

        if session is not None:
            try:
                revoked = await asyncio.wait_for(
                    _revoke_in_session(session), timeout=self._db_timeout_s
                )
            except TimeoutError as exc:
                raise AuthUnavailableError("API key revocation timed out") from exc
            except Exception as exc:
                raise AuthUnavailableError("API key revocation failed") from exc
            if not revoked:
                return False
            AUTH_EVENTS.labels(kind="api_key_revoke", outcome="ok").inc()
            return True

        async def _revoke() -> bool:
            async with self._session_factory() as sess:
                ok = await _revoke_in_session(sess)
                if not ok:
                    return False
                await sess.commit()
                return True

        try:
            revoked = await asyncio.wait_for(_revoke(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            raise AuthUnavailableError("API key revocation timed out") from exc
        except Exception as exc:
            raise AuthUnavailableError("API key revocation failed") from exc

        if not revoked:
            return False

        AUTH_EVENTS.labels(kind="api_key_revoke", outcome="ok").inc()
        return True

    async def _maybe_touch_last_used(self, row: ApiKey, now: datetime) -> None:
        if row.last_used_at is not None:
            last = row.last_used_at
            if last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if (now - last).total_seconds() < self._last_used_interval_s:
                return
        try:
            async with self._session_factory() as sess:
                await sess.execute(
                    update(ApiKey).where(ApiKey.id == row.id).values(last_used_at=now)
                )
                await sess.commit()
        except Exception:
            logger.debug("Best-effort last_used_at update skipped for key_id=%s", row.id)

    async def authenticate_key(self, raw_key: str) -> AuthContext:
        """Verify an API key authoritatively against PostgreSQL using prefix + SHA-256."""
        prefix, _ = _parse_raw_api_key(raw_key)
        candidate_hash = _sha256_hex(raw_key)

        async def _lookup_db() -> list[ApiKey]:
            async with self._session_factory() as sess:
                stmt = (
                    select(ApiKey)
                    .where(ApiKey.prefix == prefix)
                    .limit(_MAX_PREFIX_CANDIDATES)
                )
                return list((await sess.execute(stmt)).scalars().all())

        try:
            candidates = await asyncio.wait_for(_lookup_db(), timeout=self._db_timeout_s)
        except TimeoutError as exc:
            AUTH_EVENTS.labels(kind="api_key_auth", outcome="unavailable").inc()
            raise AuthUnavailableError("API key lookup timed out") from exc
        except Exception as exc:
            AUTH_EVENTS.labels(kind="api_key_auth", outcome="unavailable").inc()
            raise AuthUnavailableError("API key lookup failed") from exc

        matched: ApiKey | None = None
        for row in candidates:
            if hmac.compare_digest(row.key_hash, candidate_hash):
                matched = row

        if matched is None:
            AUTH_EVENTS.labels(kind="api_key_auth", outcome="invalid").inc()
            raise AuthenticationError("Invalid API key")

        if matched.revoked:
            AUTH_EVENTS.labels(kind="api_key_auth", outcome="revoked").inc()
            raise AuthenticationError("API key has been revoked")

        now = datetime.now(UTC)
        await self._maybe_touch_last_used(matched, now)

        AUTH_EVENTS.labels(kind="api_key_auth", outcome="ok").inc()
        return AuthContext(
            key_id=matched.id,
            tenant_id=matched.tenant_id,
            prefix=matched.prefix,
            role=matched.role,
        )


class RefreshTokenStore:
    """Redis-backed atomic refresh-token family store with replay detection."""

    def __init__(self, redis: Any, *, timeout_s: float = 2.0) -> None:
        if redis is None:
            raise AuthConfigError("Redis client is required for RefreshTokenStore")
        self._redis = redis
        self._timeout_s = float(timeout_s)

    @staticmethod
    def _family_key(family_id: str) -> str:
        return f"auth:jwt_rt:{{{encode_key_component(family_id)}}}:state"

    async def register_family(
        self, *, family_id: str, jti: str, user_id: str, ttl_s: int
    ) -> None:
        """Atomically persist a newly issued refresh-token family and TTL in Redis."""
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or ttl_s < 1:
            raise AuthConfigError("ttl_s must be a positive integer")
        key = self._family_key(family_id)
        try:
            await asyncio.wait_for(
                self._redis.eval(
                    _LUA_REGISTER_REFRESH,
                    1,
                    key,
                    jti,
                    user_id,
                    str(ttl_s),
                ),
                timeout=self._timeout_s,
            )
        except (RedisError, TimeoutError) as exc:
            AUTH_EVENTS.labels(kind="refresh_register", outcome="unavailable").inc()
            raise AuthUnavailableError("Refresh token store unavailable") from exc

    async def rotate(
        self, *, family_id: str, presented_jti: str, new_jti: str, ttl_s: int
    ) -> str:
        """Atomically rotate a single-use refresh token or revoke the family on replay."""
        key = self._family_key(family_id)
        try:
            res = await asyncio.wait_for(
                self._redis.eval(
                    _LUA_ROTATE_REFRESH,
                    1,
                    key,
                    presented_jti,
                    new_jti,
                    str(ttl_s),
                ),
                timeout=self._timeout_s,
            )
        except (RedisError, TimeoutError) as exc:
            AUTH_EVENTS.labels(kind="refresh_rotate", outcome="unavailable").inc()
            raise AuthUnavailableError("Refresh token store unavailable") from exc

        if not isinstance(res, (list, tuple)) or len(res) < 2:
            raise AuthUnavailableError("Invalid response from refresh token store")

        status_flag = res[0].decode("utf-8") if isinstance(res[0], bytes) else str(res[0])
        detail = res[1].decode("utf-8") if isinstance(res[1], bytes) else str(res[1])
        if status_flag != "OK":
            AUTH_EVENTS.labels(kind="refresh_rotate", outcome=detail.lower()).inc()
            raise AuthenticationError(f"Refresh token rejected: {detail}")

        AUTH_EVENTS.labels(kind="refresh_rotate", outcome="ok").inc()
        return detail

    async def revoke_family(self, *, family_id: str, ttl_s: int = DEFAULT_REFRESH_TTL_S) -> None:
        """Atomically revoke an entire refresh-token family and refresh its TTL."""
        if isinstance(ttl_s, bool) or not isinstance(ttl_s, int) or ttl_s < 1:
            raise AuthConfigError("ttl_s must be a positive integer")
        key = self._family_key(family_id)
        try:
            await asyncio.wait_for(
                self._redis.eval(
                    _LUA_REVOKE_REFRESH,
                    1,
                    key,
                    str(ttl_s),
                ),
                timeout=self._timeout_s,
            )
        except (RedisError, TimeoutError) as exc:
            AUTH_EVENTS.labels(kind="refresh_revoke", outcome="unavailable").inc()
            raise AuthUnavailableError("Refresh token store unavailable") from exc
        AUTH_EVENTS.labels(kind="refresh_revoke", outcome="ok").inc()


class JWTService:
    """HS256 JWT issuer and verifier with Redis-backed refresh family rotation."""

    def __init__(
        self,
        config: JWTConfig,
        *,
        refresh_store: RefreshTokenStore | None = None,
    ) -> None:
        self._config = config
        self._refresh_store = refresh_store

    @property
    def config(self) -> JWTConfig:
        """Validated JWT configuration."""
        return self._config

    def _encode_token(
        self,
        *,
        user_id: str,
        role: Literal["admin", "viewer"],
        tenant_id: str | None,
        family_id: str,
        jti: str,
        token_type: Literal["access", "refresh"],
        ttl_s: int,
        now_ts: int,
    ) -> str:
        claims: dict[str, Any] = {
            "iss": self._config.issuer,
            "aud": self._config.audience,
            "iat": now_ts,
            "exp": now_ts + ttl_s,
            "sub": user_id,
            "role": role,
            "tenant_id": tenant_id,
            "jti": jti,
            "family_id": family_id,
            "token_type": token_type,
        }
        return jwt.encode(claims, self._config.secret, algorithm=JWT_ALGORITHM)

    def _verify_token(
        self,
        token: str,
        *,
        expected_type: Literal["access", "refresh"],
    ) -> JWTPrincipal:
        if not isinstance(token, str) or not token.strip():
            raise AuthenticationError("Missing JWT")
        try:
            unverified_hdr = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Malformed JWT header") from exc
        if unverified_hdr.get("alg") != JWT_ALGORITHM:
            raise AuthenticationError("Unsupported JWT algorithm")

        try:
            payload = jwt.decode(
                token,
                self._config.secret,
                algorithms=[JWT_ALGORITHM],
                issuer=self._config.issuer,
                audience=self._config.audience,
                options={
                    "require": [
                        "iss",
                        "aud",
                        "iat",
                        "exp",
                        "sub",
                        "role",
                        "jti",
                        "family_id",
                        "token_type",
                    ]
                },
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthenticationError("JWT has expired") from exc
        except jwt.PyJWTError as exc:
            raise AuthenticationError("Invalid JWT") from exc

        token_type = payload.get("token_type")
        if token_type not in _VALID_TOKEN_TYPES or token_type != expected_type:
            raise AuthenticationError("Invalid JWT token_type")

        role = payload.get("role")
        if role not in _VALID_USER_ROLES:
            raise AuthenticationError("Invalid JWT role")

        sub = payload.get("sub")
        jti = payload.get("jti")
        family_id = payload.get("family_id")
        if (
            not isinstance(sub, str)
            or not sub.strip()
            or not isinstance(jti, str)
            or not jti.strip()
            or not isinstance(family_id, str)
            or not family_id.strip()
        ):
            raise AuthenticationError("Invalid JWT subject or token identifiers")

        tenant_id = payload.get("tenant_id")
        if tenant_id is not None and (not isinstance(tenant_id, str) or not tenant_id.strip()):
            raise AuthenticationError("Invalid JWT tenant_id")

        return JWTPrincipal(
            user_id=sub,
            role=role,
            tenant_id=tenant_id,
            jti=jti,
            family_id=family_id,
            token_type=token_type,
        )

    def verify_access_token(self, token: str) -> JWTPrincipal:
        """Verify an HS256 access token."""
        return self._verify_token(token, expected_type="access")

    def verify_refresh_token(self, token: str) -> JWTPrincipal:
        """Verify an HS256 refresh token signature and claims (without rotating)."""
        return self._verify_token(token, expected_type="refresh")

    async def issue_token_pair(
        self,
        *,
        user_id: str,
        role: Literal["admin", "viewer"],
        tenant_id: str | None,
    ) -> TokenPair:
        """Issue a new access + refresh token pair and register its refresh family."""
        if not isinstance(user_id, str) or not user_id.strip():
            raise AuthConfigError("user_id must be a non-empty string")
        if role not in _VALID_USER_ROLES:
            raise AuthConfigError("role must be 'admin' or 'viewer'")
        if role == "viewer" and (not isinstance(tenant_id, str) or not tenant_id.strip()):
            raise AuthorizationError("Viewer users must be bound to a tenant_id")

        now_ts = int(datetime.now(UTC).timestamp())
        family_id = uuid.uuid4().hex
        access_jti = uuid.uuid4().hex
        refresh_jti = uuid.uuid4().hex

        if self._refresh_store is None:
            raise AuthUnavailableError("Refresh token store is not configured")
        await self._refresh_store.register_family(
            family_id=family_id,
            jti=refresh_jti,
            user_id=user_id,
            ttl_s=self._config.refresh_ttl_s,
        )

        access_token = self._encode_token(
            user_id=user_id,
            role=role,
            tenant_id=tenant_id,
            family_id=family_id,
            jti=access_jti,
            token_type="access",
            ttl_s=self._config.access_ttl_s,
            now_ts=now_ts,
        )
        refresh_token = self._encode_token(
            user_id=user_id,
            role=role,
            tenant_id=tenant_id,
            family_id=family_id,
            jti=refresh_jti,
            token_type="refresh",
            ttl_s=self._config.refresh_ttl_s,
            now_ts=now_ts,
        )
        AUTH_EVENTS.labels(kind="jwt_issue", outcome="ok").inc()
        return TokenPair(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_in=self._config.access_ttl_s,
        )

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """Verify and atomically rotate a refresh token, revoking its family on replay."""
        if self._refresh_store is None:
            raise AuthUnavailableError("Refresh token store is not configured")
        principal = self.verify_refresh_token(refresh_token)
        if principal.role == "viewer" and not principal.tenant_id:
            raise AuthorizationError("Viewer refresh token lacks tenant_id")

        new_refresh_jti = uuid.uuid4().hex
        new_access_jti = uuid.uuid4().hex
        sub = await self._refresh_store.rotate(
            family_id=principal.family_id,
            presented_jti=principal.jti,
            new_jti=new_refresh_jti,
            ttl_s=self._config.refresh_ttl_s,
        )
        if sub != principal.user_id:
            raise AuthenticationError("Refresh token subject mismatch")

        now_ts = int(datetime.now(UTC).timestamp())
        access_token = self._encode_token(
            user_id=principal.user_id,
            role=principal.role,
            tenant_id=principal.tenant_id,
            family_id=principal.family_id,
            jti=new_access_jti,
            token_type="access",
            ttl_s=self._config.access_ttl_s,
            now_ts=now_ts,
        )
        new_refresh_token = self._encode_token(
            user_id=principal.user_id,
            role=principal.role,
            tenant_id=principal.tenant_id,
            family_id=principal.family_id,
            jti=new_refresh_jti,
            token_type="refresh",
            ttl_s=self._config.refresh_ttl_s,
            now_ts=now_ts,
        )
        return TokenPair(
            access_token=access_token,
            refresh_token=new_refresh_token,
            expires_in=self._config.access_ttl_s,
        )

    async def logout(self, refresh_token: str) -> None:
        """Revoke the refresh-token family associated with the given refresh token."""
        if self._refresh_store is None:
            raise AuthUnavailableError("Refresh token store is not configured")
        principal = self.verify_refresh_token(refresh_token)
        await self._refresh_store.revoke_family(
            family_id=principal.family_id,
            ttl_s=self._config.refresh_ttl_s,
        )


def _http_error(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    req_id = getattr(request.state, "request_id", "unknown") if request is not None else "unknown"
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message, "request_id": req_id}},
        headers=headers,
    )


def _extract_bearer_token(authorization: str | None) -> str | None:
    if authorization is None:
        return None
    parts = authorization.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthenticationError("Invalid Authorization header scheme")
    return parts[1].strip()


def enforce_tenant_scope(
    principal: JWTPrincipal,
    requested_tenant_id: str | None = None,
) -> str | None:
    """Enforce RBAC tenant isolation for viewer vs admin principals."""
    if principal.role == "admin":
        return requested_tenant_id
    if not principal.tenant_id:
        raise AuthorizationError("Viewer principal must have a tenant_id")
    if requested_tenant_id is not None and requested_tenant_id != principal.tenant_id:
        raise AuthorizationError("Viewer cannot access another tenant's resources")
    return principal.tenant_id


def make_require_api_key(
    service: ApiKeyService | None = None,
) -> Callable[..., Any]:
    """Create a FastAPI dependency that validates API keys and sets request.state.tenant_id."""

    async def _dependency(
        request: Request,
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None),
    ) -> AuthContext:
        svc = (
            service
            if service is not None
            else getattr(request.app.state, "api_key_service", None)
        )
        if svc is None:
            raise _http_error(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="UNAVAILABLE",
                message="API key authentication service is unavailable",
                request=request,
            )
        try:
            bearer = _extract_bearer_token(authorization)
            if bearer is not None and x_api_key is not None and bearer != x_api_key.strip():
                raise AuthenticationError("Conflicting API key headers")
            raw_key = bearer if bearer is not None else (x_api_key.strip() if x_api_key else "")
            if not raw_key:
                raise AuthenticationError("Missing API key")
            ctx = await svc.authenticate_key(raw_key)
        except AuthenticationError as exc:
            raise _http_error(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code="UNAUTHORIZED",
                message=str(exc),
                request=request,
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        except AuthUnavailableError as exc:
            raise _http_error(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="UNAVAILABLE",
                message=str(exc),
                request=request,
            ) from exc

        request.state.tenant_id = ctx.tenant_id
        request.state.api_key_id = str(ctx.key_id)
        return ctx

    return _dependency


def make_require_jwt(
    service: JWTService | None = None,
) -> Callable[..., Any]:
    """Create a FastAPI dependency that verifies HS256 access tokens."""

    async def _dependency(
        request: Request,
        authorization: str | None = Header(default=None),
    ) -> JWTPrincipal:
        svc = service if service is not None else getattr(request.app.state, "jwt_service", None)
        if svc is None:
            raise _http_error(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code="UNAVAILABLE",
                message="JWT authentication service is unavailable",
                request=request,
            )
        try:
            token = _extract_bearer_token(authorization)
            if not token:
                raise AuthenticationError("Missing bearer token")
            principal = svc.verify_access_token(token)
        except AuthenticationError as exc:
            raise _http_error(
                status_code=status.HTTP_401_UNAUTHORIZED,
                code="UNAUTHORIZED",
                message=str(exc),
                request=request,
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc

        if principal.role == "viewer" and not principal.tenant_id:
            raise _http_error(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN",
                message="Viewer accounts require a tenant_id",
                request=request,
            )

        request.state.user_id = principal.user_id
        request.state.role = principal.role
        if principal.tenant_id is not None:
            request.state.tenant_id = principal.tenant_id
        return principal

    return _dependency


require_api_key = make_require_api_key()
require_jwt = make_require_jwt()


async def require_admin(
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_jwt)],
) -> JWTPrincipal:
    """Require an authenticated admin JWT principal."""
    if principal.role != "admin":
        raise _http_error(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Admin role required",
            request=request,
        )
    return principal


async def require_viewer(
    request: Request,
    principal: Annotated[JWTPrincipal, Depends(require_jwt)],
) -> JWTPrincipal:
    """Require an authenticated viewer (with tenant_id) or admin JWT principal."""
    if principal.role == "viewer" and not principal.tenant_id:
        raise _http_error(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Viewer accounts require a tenant_id",
            request=request,
        )
    return principal
