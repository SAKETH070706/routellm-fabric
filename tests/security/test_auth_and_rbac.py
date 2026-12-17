"""Offline unit tests for M5.4c-1 authentication core (API keys, Argon2, JWT, RBAC).

Note: Redis operations use an in-memory fake Redis double that simulates atomic
eval/hash/key operations. Live Redis 7 Lua execution is not exercised here.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import jwt
import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from routellm.db.models import ApiKey
from routellm.security import (
    JWT_ALGORITHM,
    ApiKeyService,
    AuthConfigError,
    AuthContext,
    AuthenticationError,
    AuthorizationError,
    AuthUnavailableError,
    JWTConfig,
    JWTPrincipal,
    JWTService,
    PasswordHasher,
    RefreshTokenStore,
    enforce_tenant_scope,
    require_admin,
    require_api_key,
    require_viewer,
)

_STRONG_SECRET = "super-secret-jwt-signing-key-32bytes-minimum!"


@dataclass
class _ApiKeyRow:
    id: uuid.UUID
    tenant_id: str
    prefix: str
    key_hash: str
    role: str
    revoked: bool
    last_used_at: datetime | None
    created_at: datetime


class _InMemoryApiKeyDB:
    """In-memory async SQLAlchemy session double for ApiKey persistence."""

    def __init__(self) -> None:
        self.rows: list[_ApiKeyRow] = []
        self.touch_count = 0
        self.fail_on_query: Exception | None = None

    def session_factory(self) -> Any:
        db = self

        class _Result:
            def __init__(self, items: list[_ApiKeyRow]) -> None:
                self._items = items

            def scalar_one_or_none(self) -> _ApiKeyRow | None:
                return self._items[0] if self._items else None

            def scalars(self) -> _Result:
                return self

            def all(self) -> list[_ApiKeyRow]:
                return list(self._items)

        class _Session:
            def __init__(self) -> None:
                self._pending: list[ApiKey] = []

            def add(self, obj: ApiKey) -> None:
                self._pending.append(obj)

            async def flush(self) -> None:
                for obj in self._pending:
                    if obj.id is None:
                        obj.id = uuid.uuid4()
                    if obj.created_at is None:
                        obj.created_at = datetime.now(UTC)

            async def commit(self) -> None:
                for obj in self._pending:
                    row = _ApiKeyRow(
                        id=obj.id or uuid.uuid4(),
                        tenant_id=obj.tenant_id,
                        prefix=obj.prefix,
                        key_hash=obj.key_hash,
                        role=obj.role,
                        revoked=bool(obj.revoked),
                        last_used_at=obj.last_used_at,
                        created_at=obj.created_at or datetime.now(UTC),
                    )
                    db.rows.append(row)
                    obj.id = row.id
                    obj.created_at = row.created_at
                self._pending.clear()

            async def refresh(self, obj: ApiKey) -> None:
                return

            async def execute(self, stmt: Any) -> _Result:
                if db.fail_on_query is not None:
                    raise db.fail_on_query
                sql_str = str(stmt)
                params = stmt.compile().params
                if sql_str.lstrip().upper().startswith("UPDATE"):
                    db.touch_count += 1
                    target_id = next(
                        iter(v for v in params.values() if isinstance(v, uuid.UUID)),
                        None,
                    )
                    last_used = next(
                        iter(v for v in params.values() if isinstance(v, datetime)),
                        None,
                    )
                    for row in db.rows:
                        if row.id == target_id:
                            row.last_used_at = last_used
                    return _Result([])

                if "WHERE api_keys.id" in sql_str:
                    key_id = next(
                        iter(v for v in params.values() if isinstance(v, uuid.UUID)),
                        None,
                    )
                    return _Result([r for r in db.rows if r.id == key_id])
                if "WHERE api_keys.prefix" in sql_str:
                    prefix = next(
                        iter(v for v in params.values() if isinstance(v, str)),
                        None,
                    )
                    return _Result([r for r in db.rows if r.prefix == prefix])
                return _Result(list(db.rows))

        @asynccontextmanager
        async def _ctx() -> Any:
            yield _Session()

        return _ctx


class _FakeAuthRedis:
    """In-memory fake Redis simulating atomic refresh-family Lua scripts."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttls: dict[str, int] = {}
        self.eval_calls: int = 0
        self.fail_on_call = False
        self.lock = asyncio.Lock()

    def _check_fail(self) -> None:
        if self.fail_on_call:
            raise RedisError("simulated redis outage")

    async def eval(self, script: str, numkeys: int, *args: str) -> Any:
        self._check_fail()
        async with self.lock:
            self.eval_calls += 1
            keys = list(args[:numkeys])
            argv = list(args[numkeys:])
            fam_key = keys[0]

            # _LUA_REGISTER_REFRESH
            if "current_jti" in script and "REPLAY_DETECTED" not in script:
                jti, sub, ttl_s = argv[0], argv[1], int(argv[2])
                self.hashes[fam_key] = {"current_jti": jti, "revoked": "0", "sub": sub}
                self.ttls[fam_key] = ttl_s
                return 1

            # _LUA_REVOKE_REFRESH
            if "REPLAY_DETECTED" not in script:
                ttl_s = int(argv[0])
                bucket = self.hashes.setdefault(fam_key, {})
                bucket["revoked"] = "1"
                self.ttls[fam_key] = ttl_s
                return 1

            # _LUA_ROTATE_REFRESH
            presented_jti, new_jti, ttl_s = argv[0], argv[1], int(argv[2])
            if fam_key not in self.hashes:
                return ["ERR", "UNKNOWN_FAMILY"]
            state = self.hashes[fam_key]
            if state.get("revoked") == "1":
                return ["ERR", "FAMILY_REVOKED"]
            cur = state.get("current_jti")
            sub = state.get("sub")
            if cur is None or sub is None:
                return ["ERR", "CORRUPTED_STATE"]
            if cur != presented_jti:
                state["revoked"] = "1"
                self.ttls[fam_key] = ttl_s
                return ["ERR", "REPLAY_DETECTED"]
            state["current_jti"] = new_jti
            self.ttls[fam_key] = ttl_s
            return ["OK", sub]


class TestApiKeyAuthentication:
    """Tests for API key generation, hashing, prefix collisions, and DB-authoritative revocation."""

    async def test_create_hash_only_and_authenticate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db = _InMemoryApiKeyDB()
        svc = ApiKeyService(db.session_factory(), last_used_interval_s=60.0)

        created = await svc.create_key(tenant_id="tenant-alpha", role="client")
        assert created.raw_key.startswith(f"rlf_{created.prefix}_")
        assert len(created.prefix) == 12
        assert len(db.rows) == 1
        assert db.rows[0].key_hash == hashlib.sha256(created.raw_key.encode()).hexdigest()
        assert db.rows[0].key_hash != created.raw_key

        compare_calls = 0
        real_compare = hmac.compare_digest

        def _spy_compare(a: Any, b: Any) -> bool:
            nonlocal compare_calls
            compare_calls += 1
            return real_compare(a, b)

        monkeypatch.setattr(hmac, "compare_digest", _spy_compare)
        ctx = await svc.authenticate_key(created.raw_key)
        assert ctx == AuthContext(
            key_id=created.id,
            tenant_id="tenant-alpha",
            prefix=created.prefix,
            role="client",
        )
        assert compare_calls >= 1
        # Throttled last_used_at: second immediate call does not execute extra UPDATE
        ctx2 = await svc.authenticate_key(created.raw_key)
        assert ctx2.tenant_id == "tenant-alpha"
        assert db.touch_count == 1

    async def test_invalid_and_unknown_prefix_rejected(self) -> None:
        db = _InMemoryApiKeyDB()
        svc = ApiKeyService(db.session_factory())
        await svc.create_key(tenant_id="t1")

        for bad in ("", "bearer abc", "rlf_short_secret", f"rlf_{'0' * 12}_{'a' * 40}"):
            with pytest.raises(AuthenticationError):
                await svc.authenticate_key(bad)

    async def test_revocation_is_immediately_authoritative(self) -> None:
        db = _InMemoryApiKeyDB()
        svc = ApiKeyService(db.session_factory())
        created = await svc.create_key(tenant_id="t1")

        assert (await svc.authenticate_key(created.raw_key)).tenant_id == "t1"
        assert await svc.revoke_key(created.id) is True

        with pytest.raises(AuthenticationError):
            await svc.authenticate_key(created.raw_key)

    async def test_prefix_collision_handled_independently(self) -> None:
        db = _InMemoryApiKeyDB()
        svc = ApiKeyService(db.session_factory())

        shared_prefix = "deadbeefcafe"
        raw_1 = f"rlf_{shared_prefix}_{secrets.token_urlsafe(32)}"
        raw_2 = f"rlf_{shared_prefix}_{secrets.token_urlsafe(32)}"
        raw_invalid = f"rlf_{shared_prefix}_{secrets.token_urlsafe(32)}"

        row_1 = _ApiKeyRow(
            id=uuid.uuid4(),
            tenant_id="tenant-one",
            prefix=shared_prefix,
            key_hash=hashlib.sha256(raw_1.encode("utf-8")).hexdigest(),
            role="client",
            revoked=False,
            last_used_at=None,
            created_at=datetime.now(UTC),
        )
        row_2 = _ApiKeyRow(
            id=uuid.uuid4(),
            tenant_id="tenant-two",
            prefix=shared_prefix,
            key_hash=hashlib.sha256(raw_2.encode("utf-8")).hexdigest(),
            role="admin",
            revoked=False,
            last_used_at=None,
            created_at=datetime.now(UTC),
        )
        db.rows.extend([row_1, row_2])

        ctx_1 = await svc.authenticate_key(raw_1)
        ctx_2 = await svc.authenticate_key(raw_2)
        assert ctx_1.tenant_id == "tenant-one"
        assert ctx_2.tenant_id == "tenant-two"

        # Invalid key sharing the same prefix is rejected
        with pytest.raises(AuthenticationError):
            await svc.authenticate_key(raw_invalid)

        # Revoking row_1 does not revoke row_2
        assert await svc.revoke_key(row_1.id) is True
        with pytest.raises(AuthenticationError):
            await svc.authenticate_key(raw_1)
        assert (await svc.authenticate_key(raw_2)).tenant_id == "tenant-two"

    async def test_database_failure_fails_closed(self) -> None:
        db = _InMemoryApiKeyDB()
        svc = ApiKeyService(db.session_factory())
        created = await svc.create_key(tenant_id="t1")

        db.fail_on_query = RuntimeError("postgres connection lost")
        with pytest.raises(AuthUnavailableError):
            await svc.authenticate_key(created.raw_key)


class TestPasswordHasher:
    """Tests for Argon2id hashing, verification, and malformed hash safety."""

    def test_hash_verify_and_malformed_hashes(self) -> None:
        hasher = PasswordHasher()
        pw = "correct-horse-battery-staple!"
        hashed = hasher.hash_password(pw)
        assert hashed != pw
        assert hashed.startswith("$argon2")
        assert hasher.verify_password(hashed, pw) is True
        assert hasher.verify_password(hashed, "wrong-password") is False
        assert hasher.verify_password("not-a-valid-argon2-hash", pw) is False
        assert hasher.verify_password("", pw) is False
        assert hasher.verify_password(hashed, "") is False
        hasher.dummy_verify("unknown-user-password")


class TestJWTAndRefreshFamilies:
    """Tests for HS256 JWT validation, pinned alg, config, and atomic refresh rotation."""

    def test_config_validation_rejects_missing_or_weak_secret(self) -> None:
        with pytest.raises(AuthConfigError):
            JWTConfig.from_env({})
        with pytest.raises(AuthConfigError):
            JWTConfig.from_env({"ROUTELLM_JWT_SECRET": "too-short"})
        cfg = JWTConfig.from_env({"ROUTELLM_JWT_SECRET": _STRONG_SECRET})
        assert cfg.access_ttl_s == 900
        assert cfg.refresh_ttl_s == 604_800

    async def test_issue_verify_and_reject_invalid_tokens(self) -> None:
        redis = _FakeAuthRedis()
        cfg = JWTConfig(secret=_STRONG_SECRET)
        svc = JWTService(cfg, refresh_store=RefreshTokenStore(redis))

        pair = await svc.issue_token_pair(user_id="u1", role="admin", tenant_id=None)
        access_p = svc.verify_access_token(pair.access_token)
        assert access_p.user_id == "u1"
        assert access_p.role == "admin"
        assert access_p.token_type == "access"

        # Wrong token type
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(pair.refresh_token)
        with pytest.raises(AuthenticationError):
            svc.verify_refresh_token(pair.access_token)

        # Wrong signature
        bad_sig = jwt.encode(
            {
                "iss": cfg.issuer,
                "aud": cfg.audience,
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
                "sub": "u1",
                "role": "admin",
                "jti": "j1",
                "family_id": "f1",
                "token_type": "access",
            },
            "wrong-secret-key-at-least-32-bytes-long!!",
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(bad_sig)

        # Wrong issuer/audience
        wrong_iss = jwt.encode(
            {
                "iss": "evil-issuer",
                "aud": cfg.audience,
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
                "sub": "u1",
                "role": "admin",
                "jti": "j1",
                "family_id": "f1",
                "token_type": "access",
            },
            cfg.secret,
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(wrong_iss)

        # Expired
        expired = jwt.encode(
            {
                "iss": cfg.issuer,
                "aud": cfg.audience,
                "iat": 1000,
                "exp": 1001,
                "sub": "u1",
                "role": "admin",
                "jti": "j1",
                "family_id": "f1",
                "token_type": "access",
            },
            cfg.secret,
            algorithm="HS256",
        )
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(expired)

        # Pinned algorithm check: alg=none and HS512 rejected
        alg_none = jwt.encode({"sub": "u1"}, "", algorithm="none")
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(alg_none)
        hs512 = jwt.encode(
            {
                "iss": cfg.issuer,
                "aud": cfg.audience,
                "iat": int(datetime.now(UTC).timestamp()),
                "exp": int((datetime.now(UTC) + timedelta(minutes=5)).timestamp()),
                "sub": "u1",
                "role": "admin",
                "jti": "j1",
                "family_id": "f1",
                "token_type": "access",
            },
            cfg.secret,
            algorithm="HS512",
        )
        with pytest.raises(AuthenticationError):
            svc.verify_access_token(hs512)
        assert JWT_ALGORITHM == "HS256"

    async def test_refresh_rotation_replay_logout_and_concurrency(self) -> None:
        redis = _FakeAuthRedis()
        svc = JWTService(JWTConfig(secret=_STRONG_SECRET), refresh_store=RefreshTokenStore(redis))

        pair1 = await svc.issue_token_pair(user_id="u-view", role="viewer", tenant_id="t-1")
        pair2 = await svc.refresh_tokens(pair1.refresh_token)
        assert pair2.refresh_token != pair1.refresh_token

        # Replay of pair1 refresh token must fail AND revoke pair2's family
        with pytest.raises(AuthenticationError):
            await svc.refresh_tokens(pair1.refresh_token)
        with pytest.raises(AuthenticationError):
            await svc.refresh_tokens(pair2.refresh_token)

        # Concurrent refresh attempts: at most one succeeds; second triggers replay revocation
        pair_c = await svc.issue_token_pair(user_id="u-conc", role="admin", tenant_id=None)
        results = await asyncio.gather(
            svc.refresh_tokens(pair_c.refresh_token),
            svc.refresh_tokens(pair_c.refresh_token),
            return_exceptions=True,
        )
        successes = [r for r in results if not isinstance(r, BaseException)]
        failures = [r for r in results if isinstance(r, AuthenticationError)]
        assert len(successes) == 1
        assert len(failures) == 1

        # Logout revokes family
        pair_out = await svc.issue_token_pair(user_id="u-out", role="admin", tenant_id=None)
        await svc.logout(pair_out.refresh_token)
        with pytest.raises(AuthenticationError):
            await svc.refresh_tokens(pair_out.refresh_token)

        # Redis unavailable fails closed
        redis.fail_on_call = True
        with pytest.raises(AuthUnavailableError):
            await svc.issue_token_pair(user_id="u-down", role="admin", tenant_id=None)


class TestFastAPIDependenciesAndRBAC:
    """Tests for require_api_key, require_jwt, require_admin, require_viewer, and tenant scope."""

    def test_fastapi_api_key_and_rbac_enforcement(self) -> None:
        db = _InMemoryApiKeyDB()
        redis = _FakeAuthRedis()
        api_svc = ApiKeyService(db.session_factory())
        jwt_svc = JWTService(
            JWTConfig(secret=_STRONG_SECRET),
            refresh_store=RefreshTokenStore(redis),
        )

        app = FastAPI()
        app.state.api_key_service = api_svc
        app.state.jwt_service = jwt_svc

        @app.get("/v1/ping")
        async def ping(
            request: Request,
            ctx: Annotated[AuthContext, Depends(require_api_key)],
        ) -> dict[str, str]:
            return {
                "state_tenant": request.state.tenant_id,
                "ctx_tenant": ctx.tenant_id,
            }

        @app.get("/admin/read")
        async def admin_read(
            principal: Annotated[JWTPrincipal, Depends(require_viewer)],
            tenant_id: str | None = None,
        ) -> dict[str, str | None]:
            try:
                scoped = enforce_tenant_scope(principal, tenant_id)
            except AuthorizationError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
            return {"role": principal.role, "scoped_tenant": scoped}

        @app.post("/admin/write")
        async def admin_write(
            principal: Annotated[JWTPrincipal, Depends(require_admin)],
        ) -> dict[str, str]:
            return {"role": principal.role}

        created = asyncio.run(api_svc.create_key(tenant_id="tenant-trusted"))
        admin_pair = asyncio.run(
            jwt_svc.issue_token_pair(user_id="admin-1", role="admin", tenant_id=None)
        )
        viewer_pair = asyncio.run(
            jwt_svc.issue_token_pair(user_id="viewer-1", role="viewer", tenant_id="tenant-a")
        )
        # Craft a viewer token missing tenant_id to verify rejection
        bad_viewer_tok = jwt_svc._encode_token(
            user_id="viewer-null",
            role="viewer",
            tenant_id=None,
            family_id="f-null",
            jti="j-null",
            token_type="access",
            ttl_s=300,
            now_ts=int(datetime.now(UTC).timestamp()),
        )

        client = TestClient(app)

        # Client-supplied X-Tenant-Id cannot override API key tenant_id
        r_ok = client.get(
            "/v1/ping",
            headers={"Authorization": f"Bearer {created.raw_key}", "X-Tenant-Id": "evil-tenant"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"state_tenant": "tenant-trusted", "ctx_tenant": "tenant-trusted"}

        assert client.get("/v1/ping").status_code == 401

        # Admin allowed on both read and write
        assert (
            client.get(
                "/admin/read?tenant_id=tenant-b",
                headers={"Authorization": f"Bearer {admin_pair.access_token}"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/admin/write",
                headers={"Authorization": f"Bearer {admin_pair.access_token}"},
            ).status_code
            == 200
        )

        # Viewer allowed read-only for own tenant, denied other tenant & admin write
        r_view_own = client.get(
            "/admin/read",
            headers={"Authorization": f"Bearer {viewer_pair.access_token}"},
        )
        assert r_view_own.status_code == 200
        assert r_view_own.json()["scoped_tenant"] == "tenant-a"

        assert (
            client.get(
                "/admin/read?tenant_id=tenant-b",
                headers={"Authorization": f"Bearer {viewer_pair.access_token}"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/admin/write",
                headers={"Authorization": f"Bearer {viewer_pair.access_token}"},
            ).status_code
            == 403
        )

        # Viewer without tenant_id rejected with 403
        assert (
            client.get(
                "/admin/read",
                headers={"Authorization": f"Bearer {bad_viewer_tok}"},
            ).status_code
            == 403
        )
        # Missing JWT -> 401
        assert client.get("/admin/read").status_code == 401

        # Database failure in API-key lookup -> 503 UNAVAILABLE
        db.fail_on_query = RuntimeError("db down")
        assert (
            client.get(
                "/v1/ping",
                headers={"Authorization": f"Bearer {created.raw_key}"},
            ).status_code
            == 503
        )

    def test_missing_app_state_services_fail_closed_503(self) -> None:
        app = FastAPI()

        @app.get("/v1/ping")
        async def ping(
            _ctx: Annotated[AuthContext, Depends(require_api_key)],
        ) -> dict[str, str]:
            return {"ok": "true"}

        @app.get("/admin/read")
        async def admin_read(
            _p: Annotated[JWTPrincipal, Depends(require_viewer)],
        ) -> dict[str, str]:
            return {"ok": "true"}

        client = TestClient(app)
        assert client.get("/v1/ping", headers={"Authorization": "Bearer rlf_x"}).status_code == 503
        assert client.get("/admin/read", headers={"Authorization": "Bearer x"}).status_code == 503

    def test_malformed_jwt_claims_and_atomic_refresh_ttl(self) -> None:
        redis = _FakeAuthRedis()
        cfg = JWTConfig(secret=_STRONG_SECRET)
        store = RefreshTokenStore(redis)
        svc = JWTService(cfg, refresh_store=store)

        now = int(datetime.now(UTC).timestamp())
        base_claims: dict[str, Any] = {
            "iss": cfg.issuer,
            "aud": cfg.audience,
            "iat": now,
            "exp": now + 300,
            "sub": "u1",
            "role": "admin",
            "tenant_id": None,
            "jti": "j1",
            "family_id": "f1",
            "token_type": "access",
        }

        bad_mutations: list[dict[str, Any]] = [
            {"sub": 123},
            {"jti": ["list-not-str"]},
            {"family_id": {"nested": "dict"}},
            {"tenant_id": 999},
            {"tenant_id": ""},
            {"role": "superuser"},
            {"token_type": "id"},
        ]
        for patch in bad_mutations:
            claims = {**base_claims, **patch}
            tok = jwt.encode(claims, cfg.secret, algorithm="HS256")
            with pytest.raises(AuthenticationError):
                svc.verify_access_token(tok)

        for required_key in ("sub", "jti", "family_id", "role", "iss", "aud"):
            claims = {k: v for k, v in base_claims.items() if k != required_key}
            tok = jwt.encode(claims, cfg.secret, algorithm="HS256")
            with pytest.raises(AuthenticationError):
                svc.verify_access_token(tok)

        # Atomic register_family and revoke_family set TTL in one eval() call each
        calls_before = redis.eval_calls
        pair = asyncio.run(svc.issue_token_pair(user_id="u-ttl", role="admin", tenant_id=None))
        assert redis.eval_calls == calls_before + 1
        principal = svc.verify_refresh_token(pair.refresh_token)
        fam_key = store._family_key(principal.family_id)
        assert redis.ttls[fam_key] == cfg.refresh_ttl_s

        asyncio.run(svc.logout(pair.refresh_token))
        assert redis.eval_calls == calls_before + 2
        assert redis.hashes[fam_key]["revoked"] == "1"
        assert redis.ttls[fam_key] == cfg.refresh_ttl_s
