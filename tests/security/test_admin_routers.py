"""Offline unit tests for M5.4c-2 admin, API-key, security, and ledger APIRouters.

Note: These tests use an in-memory SQLAlchemy session double and fake Redis
doubles (including a fake rate limiter / refresh store). Live PostgreSQL 16 and
live Redis 7 Lua integration are not exercised here.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from redis.exceptions import RedisError

from routellm.db.models import ApiKey, AuditLedgerRecord
from routellm.gateway.app import create_app
from routellm.security import (
    GENESIS_PREV_HASH,
    ApiKeyService,
    AuditLedgerService,
    JWTConfig,
    JWTService,
    PasswordHasher,
    RateLimitResult,
    RefreshTokenStore,
    auth_router,
    compute_entry_hash,
    keys_router,
    ledger_router,
    security_router,
)

_STRONG_SECRET = "super-secret-jwt-signing-key-32bytes-minimum!"


@dataclass
class _UserRow:
    id: uuid.UUID
    email: str
    password_hash: str
    role: str
    tenant_id: str | None


@dataclass
class _KeyRow:
    id: uuid.UUID
    tenant_id: str
    prefix: str
    key_hash: str
    role: str
    revoked: bool
    last_used_at: datetime | None
    created_at: datetime


@dataclass
class _ReqRow:
    id: str
    tenant_id: str | None
    status: str
    flags: list[str]
    created_at: datetime


@dataclass
class _LedgerRow:
    seq: int
    ts: datetime
    actor: str
    event: str
    payload: dict[str, Any]
    prev_hash: str
    hash: str


class _InMemoryAdminDB:
    """In-memory async session double supporting users, tenants, keys, requests, and ledger."""

    def __init__(self) -> None:
        self.tenants: set[str] = {"tenant-a", "tenant-b"}
        self.users: list[_UserRow] = []
        self.keys: list[_KeyRow] = []
        self.requests: list[_ReqRow] = []
        self.ledger: list[_LedgerRow] = []
        self.next_seq = 1
        self.fail_on_ledger = False
        self.timeout_on_verify = False

    def session_factory(self) -> Any:
        db = self

        class _Result:
            def __init__(self, items: list[Any]) -> None:
                self._items = items

            def scalar_one_or_none(self) -> Any:
                return self._items[0] if self._items else None

            def scalars(self) -> _Result:
                return self

            def all(self) -> list[Any]:
                return list(self._items)

            def first(self) -> Any:
                return self._items[0] if self._items else None

        class _Session:
            def __init__(self) -> None:
                self._pending: list[Any] = []
                self._staged_keys: list[_KeyRow] = []
                self._staged_ledger: list[_LedgerRow] = []
                self._revoked_originals: list[tuple[_KeyRow, bool]] = []

            def add(self, obj: Any) -> None:
                self._pending.append(obj)

            async def flush(self) -> None:
                for obj in list(self._pending):
                    if isinstance(obj, ApiKey):
                        row = _KeyRow(
                            id=obj.id or uuid.uuid4(),
                            tenant_id=obj.tenant_id,
                            prefix=obj.prefix,
                            key_hash=obj.key_hash,
                            role=obj.role,
                            revoked=bool(obj.revoked),
                            last_used_at=obj.last_used_at,
                            created_at=obj.created_at or datetime.now(UTC),
                        )
                        self._staged_keys.append(row)
                        obj.id = row.id
                        obj.created_at = row.created_at
                    elif isinstance(obj, AuditLedgerRecord):
                        if db.fail_on_ledger:
                            raise RuntimeError("ledger db write failure")
                        seq = db.next_seq + len(self._staged_ledger)
                        lrow = _LedgerRow(
                            seq=seq,
                            ts=obj.ts,
                            actor=obj.actor,
                            event=obj.event,
                            payload=dict(obj.payload),
                            prev_hash=obj.prev_hash,
                            hash=obj.hash,
                        )
                        self._staged_ledger.append(lrow)
                        obj.seq = seq
                self._pending.clear()

            async def commit(self) -> None:
                await self.flush()
                db.keys.extend(self._staged_keys)
                db.ledger.extend(self._staged_ledger)
                db.next_seq += len(self._staged_ledger)
                self._staged_keys.clear()
                self._staged_ledger.clear()
                self._revoked_originals.clear()

            async def rollback(self) -> None:
                self._pending.clear()
                self._staged_keys.clear()
                self._staged_ledger.clear()
                for row, orig_revoked in self._revoked_originals:
                    row.revoked = orig_revoked
                self._revoked_originals.clear()

            async def refresh(self, _obj: Any) -> None:
                return

            async def execute(self, stmt: Any) -> _Result:
                sql = str(stmt)
                params = stmt.compile().params

                if "FROM users" in sql:
                    email = next(iter(v for v in params.values() if isinstance(v, str)), None)
                    return _Result([u for u in db.users if u.email == email])

                if "FROM tenants" in sql:
                    tid = next(iter(v for v in params.values() if isinstance(v, str)), None)
                    return _Result([tid] if tid in db.tenants else [])

                if "FROM api_keys" in sql:
                    if "count(" in sql.lower():
                        tid = next(iter(v for v in params.values() if isinstance(v, str)), None)
                        filtered = [k for k in db.keys if tid is None or k.tenant_id == tid]
                        counts: dict[bool, int] = {}
                        for k in filtered:
                            counts[k.revoked] = counts.get(k.revoked, 0) + 1
                        return _Result(list(counts.items()))
                    if "WHERE api_keys.id" in sql:
                        kid = next(
                            iter(v for v in params.values() if isinstance(v, uuid.UUID)),
                            None,
                        )
                        matches = [k for k in db.keys if k.id == kid]
                        for k in matches:
                            self._revoked_originals.append((k, k.revoked))
                        return _Result(matches)
                    tid = next(iter(v for v in params.values() if isinstance(v, str)), None)
                    rows = [k for k in db.keys if tid is None or k.tenant_id == tid]
                    rows = sorted(rows, key=lambda r: r.created_at, reverse=True)
                    limit = params.get("param_1")
                    offset = params.get("param_2")
                    if isinstance(offset, int):
                        rows = rows[offset:]
                    if isinstance(limit, int):
                        rows = rows[:limit]
                    return _Result(rows)

                if "FROM requests" in sql:
                    tid = next(iter(v for v in params.values() if isinstance(v, str)), None)
                    filtered_reqs = [r for r in db.requests if tid is None or r.tenant_id == tid]
                    if "count(" in sql.lower():
                        st_counts: dict[str, int] = {}
                        for r in filtered_reqs:
                            st_counts[r.status] = st_counts.get(r.status, 0) + 1
                        return _Result(list(st_counts.items()))
                    return _Result([r.flags for r in filtered_reqs])

                if "FROM audit_ledger" in sql:
                    if db.fail_on_ledger:
                        raise RuntimeError("ledger db read failure")
                    if db.timeout_on_verify and "ORDER BY audit_ledger.seq ASC" in sql:
                        await asyncio.sleep(0.2)
                    if "audit_ledger.seq, audit_ledger.hash" in sql:
                        if not db.ledger:
                            return _Result([])
                        tail = db.ledger[-1]
                        return _Result([(tail.seq, tail.hash)])
                    if "ORDER BY audit_ledger.seq ASC" in sql:
                        last_seq = next(
                            iter(v for k, v in params.items() if "seq" in k and isinstance(v, int)),
                            0,
                        )
                        rows_asc = [r for r in db.ledger if r.seq > last_seq]
                        return _Result(rows_asc)
                    ev = next(
                        iter(
                            v
                            for k, v in params.items()
                            if "event" in k and isinstance(v, str)
                        ),
                        None,
                    )
                    rows_desc = sorted(
                        [r for r in db.ledger if ev is None or r.event == ev],
                        key=lambda r: r.seq,
                        reverse=True,
                    )
                    offset_v = params.get("param_2") if ev is None else params.get("param_2")
                    limit_v = params.get("param_1")
                    if isinstance(offset_v, int) and offset_v > 0:
                        rows_desc = rows_desc[offset_v:]
                    if isinstance(limit_v, int):
                        rows_desc = rows_desc[:limit_v]
                    return _Result(rows_desc)

                return _Result([])

        @asynccontextmanager
        async def _ctx() -> Any:
            yield _Session()

        return _ctx


class _FakeRedis:
    """In-memory fake Redis simulating refresh-family Lua scripts (not live Redis 7)."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.fail = False

    async def eval(self, script: str, numkeys: int, *args: str) -> Any:
        if self.fail:
            raise RedisError("redis down")
        keys = list(args[:numkeys])
        argv = list(args[numkeys:])
        fam_key = keys[0]
        if "current_jti" in script and "REPLAY_DETECTED" not in script:
            self.hashes[fam_key] = {"current_jti": argv[0], "revoked": "0", "sub": argv[1]}
            return 1
        if "REPLAY_DETECTED" not in script:
            bucket = self.hashes.setdefault(fam_key, {})
            bucket["revoked"] = "1"
            return 1
        if fam_key not in self.hashes:
            return ["ERR", "UNKNOWN_FAMILY"]
        st = self.hashes[fam_key]
        if st.get("revoked") == "1":
            return ["ERR", "FAMILY_REVOKED"]
        if st.get("current_jti") != argv[0]:
            st["revoked"] = "1"
            return ["ERR", "REPLAY_DETECTED"]
        st["current_jti"] = argv[1]
        return ["OK", st["sub"]]


class _FakeLoginRateLimiter:
    """In-memory stand-in for RedisRateLimiter.check_and_consume."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {}
        self.redis_down = False

    async def check_and_consume(
        self,
        key_id: str,
        *,
        est_tokens: int,
        rpm_limit: int,
        tpm_limit: int,
    ) -> RateLimitResult:
        if self.redis_down:
            return RateLimitResult(allowed=False, retry_after_s=1, reason="REDIS_UNAVAILABLE")
        count = self.calls.get(key_id, 0) + 1
        self.calls[key_id] = count
        if count > rpm_limit:
            return RateLimitResult(allowed=False, retry_after_s=30, reason="RPM_EXCEEDED")
        return RateLimitResult(
            allowed=True,
            retry_after_s=0,
            remaining_requests=rpm_limit - count,
            remaining_tokens=tpm_limit,
            reason=None,
        )


def _build_test_app() -> tuple[
    FastAPI, _InMemoryAdminDB, _FakeRedis, _FakeLoginRateLimiter, PasswordHasher
]:
    db = _InMemoryAdminDB()
    fake_redis = _FakeRedis()
    limiter = _FakeLoginRateLimiter()
    hasher = PasswordHasher()

    db.users.extend(
        [
            _UserRow(
                id=uuid.uuid4(),
                email="admin@example.com",
                password_hash=hasher.hash_password("admin-secret-pw"),
                role="admin",
                tenant_id=None,
            ),
            _UserRow(
                id=uuid.uuid4(),
                email="tenant_admin@example.com",
                password_hash=hasher.hash_password("tadmin-secret-pw"),
                role="admin",
                tenant_id="tenant-a",
            ),
            _UserRow(
                id=uuid.uuid4(),
                email="viewer@example.com",
                password_hash=hasher.hash_password("viewer-secret-pw"),
                role="viewer",
                tenant_id="tenant-a",
            ),
            _UserRow(
                id=uuid.uuid4(),
                email="badrole@example.com",
                password_hash=hasher.hash_password("badrole-secret-pw"),
                role="superadmin",
                tenant_id=None,
            ),
        ]
    )

    app = create_app(extra_routers=[auth_router, keys_router, security_router, ledger_router])
    app.state.db_session_factory = db.session_factory()
    app.state.password_hasher = hasher
    app.state.login_rate_limiter = limiter
    app.state.login_rpm_limit = 5
    app.state.api_key_service = ApiKeyService(db.session_factory())
    app.state.jwt_service = JWTService(
        JWTConfig(secret=_STRONG_SECRET),
        refresh_store=RefreshTokenStore(fake_redis),
    )
    app.state.audit_ledger = AuditLedgerService(db.session_factory(), db_timeout_s=0.05)
    return app, db, fake_redis, limiter, hasher


def _login(client: TestClient, email: str, password: str) -> dict[str, Any]:
    res = client.post("/admin/login", json={"email": email, "password": password})
    assert res.status_code == 200
    return dict(res.json())


class TestAuthRouters:
    """Tests for /admin/login, /admin/refresh, and /admin/logout."""

    def test_login_failures_dummy_verify_and_unsupported_role(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app, db, _redis, _limiter, hasher = _build_test_app()
        dummy_calls = 0
        real_dummy = hasher.dummy_verify

        def _spy_dummy(pw: str = "invalid-attempt") -> None:
            nonlocal dummy_calls
            dummy_calls += 1
            real_dummy(pw)

        monkeypatch.setattr(hasher, "dummy_verify", _spy_dummy)
        client = TestClient(app)

        r_unknown = client.post(
            "/admin/login", json={"email": "nobody@example.com", "password": "wrong"}
        )
        r_wrong_pw = client.post(
            "/admin/login", json={"email": "admin@example.com", "password": "wrong"}
        )
        assert r_unknown.status_code == 401
        assert r_wrong_pw.status_code == 401
        assert r_unknown.json()["detail"]["error"]["message"] == "Invalid email or password"
        assert r_wrong_pw.json()["detail"]["error"]["message"] == "Invalid email or password"
        assert dummy_calls == 1

        # Unsupported role rejected with 403
        r_bad_role = client.post(
            "/admin/login", json={"email": "badrole@example.com", "password": "badrole-secret-pw"}
        )
        assert r_bad_role.status_code == 403
        assert any(row.event == "auth.login_failed" for row in db.ledger)

    def test_login_rate_limit_redis_unavailable_refresh_replay_and_logout(self) -> None:
        app, db, fake_redis, limiter, _ = _build_test_app()
        client = TestClient(app)

        tokens = _login(client, "admin@example.com", "admin-secret-pw")
        assert any(row.event == "auth.login_ok" for row in db.ledger)

        # Refresh success
        r_ref = client.post("/admin/refresh", json={"refresh_token": tokens["refresh_token"]})
        assert r_ref.status_code == 200
        rotated = r_ref.json()
        assert rotated["refresh_token"] != tokens["refresh_token"]

        # Replay old refresh token -> 401 and revokes family
        assert (
            client.post(
                "/admin/refresh", json={"refresh_token": tokens["refresh_token"]}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/admin/refresh", json={"refresh_token": rotated["refresh_token"]}
            ).status_code
            == 401
        )

        # Logout revokes family idempotently and records audit event
        tokens2 = _login(client, "viewer@example.com", "viewer-secret-pw")
        r_out = client.post(
            "/admin/logout",
            json={"refresh_token": tokens2["refresh_token"]},
            headers={"Authorization": f"Bearer {tokens2['access_token']}"},
        )
        assert r_out.status_code == 200
        assert any(row.event == "auth.logout" for row in db.ledger)
        assert (
            client.post(
                "/admin/refresh", json={"refresh_token": tokens2["refresh_token"]}
            ).status_code
            == 401
        )

        # Rate limiting -> 429 with Retry-After
        app.state.login_rpm_limit = 1
        assert (
            client.post(
                "/admin/login", json={"email": "rl@example.com", "password": "pw"}
            ).status_code
            == 401
        )
        r_429 = client.post("/admin/login", json={"email": "rl@example.com", "password": "pw"})
        assert r_429.status_code == 429
        assert r_429.headers.get("Retry-After") == "30"

        # Redis unavailable -> 503
        limiter.redis_down = True
        assert (
            client.post(
                "/admin/login", json={"email": "admin@example.com", "password": "admin-secret-pw"}
            ).status_code
            == 503
        )
        limiter.redis_down = False
        app.state.login_rpm_limit = 10
        fake_redis.fail = True
        assert (
            client.post(
                "/admin/login", json={"email": "admin@example.com", "password": "admin-secret-pw"}
            ).status_code
            == 503
        )

    def test_missing_app_state_fails_closed_503(self) -> None:
        app = create_app(extra_routers=[auth_router, keys_router, security_router, ledger_router])
        client = TestClient(app)
        assert (
            client.post("/admin/login", json={"email": "a@b.com", "password": "pw"}).status_code
            == 503
        )
        assert client.get("/admin/keys", headers={"Authorization": "Bearer x"}).status_code == 503


class TestApiKeyAndSecurityRouters:
    """Tests for /admin/keys and /admin/security/summary."""

    def test_key_lifecycle_rbac_tenant_isolation_and_no_secret_leakage(self) -> None:
        app, db, _redis, _limiter, _ = _build_test_app()
        client = TestClient(app)

        admin_tok = _login(client, "admin@example.com", "admin-secret-pw")["access_token"]
        tadmin_tok = _login(client, "tenant_admin@example.com", "tadmin-secret-pw")["access_token"]
        viewer_tok = _login(client, "viewer@example.com", "viewer-secret-pw")["access_token"]

        # Viewer cannot create keys
        assert (
            client.post(
                "/admin/keys",
                json={"tenant_id": "tenant-a"},
                headers={"Authorization": f"Bearer {viewer_tok}"},
            ).status_code
            == 403
        )

        # Tenant-scoped admin cannot create key for another tenant
        assert (
            client.post(
                "/admin/keys",
                json={"tenant_id": "tenant-b"},
                headers={"Authorization": f"Bearer {tadmin_tok}"},
            ).status_code
            == 403
        )

        # Global admin unknown tenant -> 404
        assert (
            client.post(
                "/admin/keys",
                json={"tenant_id": "missing-tenant"},
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 404
        )

        # Global admin creates keys for tenant-a and tenant-b
        r_ca = client.post(
            "/admin/keys",
            json={"tenant_id": "tenant-a", "role": "client"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        r_cb = client.post(
            "/admin/keys",
            json={"tenant_id": "tenant-b", "role": "client"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_ca.status_code == 201
        assert r_cb.status_code == 201
        raw_a = r_ca.json()["raw_key"]
        raw_b = r_cb.json()["raw_key"]
        assert raw_a.startswith("rlf_")

        # Neither list response nor audit ledger contains raw_key or key_hash
        r_list_admin = client.get(
            "/admin/keys?limit=1&offset=0",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_list_admin.status_code == 200
        assert len(r_list_admin.json()["items"]) == 1
        assert raw_a not in r_list_admin.text and raw_b not in r_list_admin.text
        assert "key_hash" not in r_list_admin.text
        for entry in db.ledger:
            assert raw_a not in str(entry.payload)
            assert raw_b not in str(entry.payload)

        # Viewer listing is tenant-scoped; cross-tenant denied
        r_list_view = client.get("/admin/keys", headers={"Authorization": f"Bearer {viewer_tok}"})
        assert r_list_view.status_code == 200
        assert all(item["tenant_id"] == "tenant-a" for item in r_list_view.json()["items"])
        assert (
            client.get(
                "/admin/keys?tenant_id=tenant-b",
                headers={"Authorization": f"Bearer {viewer_tok}"},
            ).status_code
            == 403
        )

        # Invalid pagination -> 422
        assert (
            client.get(
                "/admin/keys?limit=0",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 422
        )

        # Tenant-scoped admin cannot revoke key belonging to tenant-b
        key_b_id = r_cb.json()["id"]
        assert (
            client.post(
                f"/admin/keys/{key_b_id}/revoke",
                headers={"Authorization": f"Bearer {tadmin_tok}"},
            ).status_code
            == 403
        )

        # Global admin revokes key_a -> audited
        key_a_id = r_ca.json()["id"]
        r_rev = client.post(
            f"/admin/keys/{key_a_id}/revoke",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_rev.status_code == 200
        assert r_rev.json()["revoked"] is True
        assert any(row.event == "api_key.revoked" for row in db.ledger)

    def test_security_summary_tenant_isolation_and_honest_missing_metrics(self) -> None:
        app, db, _redis, _limiter, _ = _build_test_app()
        db.requests.extend(
            [
                _ReqRow("r1", "tenant-a", "blocked", ["INJECTION_OVERRIDE"], datetime.now(UTC)),
                _ReqRow("r2", "tenant-a", "ok", [], datetime.now(UTC)),
                _ReqRow("r3", "tenant-b", "blocked", ["ABUSE_OVERSIZE"], datetime.now(UTC)),
            ]
        )
        client = TestClient(app)
        admin_tok = _login(client, "admin@example.com", "admin-secret-pw")["access_token"]
        viewer_tok = _login(client, "viewer@example.com", "viewer-secret-pw")["access_token"]

        r_admin = client.get(
            "/admin/security/summary",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_admin.status_code == 200
        body_a = r_admin.json()
        assert body_a["total_requests"] == 3
        assert body_a["blocked_requests"] == 2
        assert body_a["security_enabled"] is None
        assert body_a["budget_burn_usd"] is None
        assert body_a["rate_limit_events"] is None

        r_view = client.get(
            "/admin/security/summary",
            headers={"Authorization": f"Bearer {viewer_tok}"},
        )
        assert r_view.status_code == 200
        assert r_view.json()["tenant_id"] == "tenant-a"
        assert r_view.json()["total_requests"] == 2
        assert r_view.json()["blocked_requests"] == 1
        assert (
            client.get(
                "/admin/security/summary?tenant_id=tenant-b",
                headers={"Authorization": f"Bearer {viewer_tok}"},
            ).status_code
            == 403
        )


class TestLedgerRouters:
    """Tests for admin-only /admin/ledger and /admin/ledger/verify."""

    def test_ledger_query_verify_tamper_and_failures(self) -> None:
        app, db, _redis, _limiter, _ = _build_test_app()
        client = TestClient(app)
        admin_tok = _login(client, "admin@example.com", "admin-secret-pw")["access_token"]
        viewer_tok = _login(client, "viewer@example.com", "viewer-secret-pw")["access_token"]

        # Viewer denied on both /admin/ledger and /admin/ledger/verify
        assert (
            client.get(
                "/admin/ledger", headers={"Authorization": f"Bearer {viewer_tok}"}
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/admin/ledger/verify", headers={"Authorization": f"Bearer {viewer_tok}"}
            ).status_code
            == 403
        )

        # Append sanitized entry with sensitive field
        svc: AuditLedgerService = app.state.audit_ledger
        asyncio.run(
            svc.append(
                actor="admin",
                event="config.updated",
                payload={"apiKey": "sk-" + "1234567890abcdef1234567890", "enc_key_id": "k1"},
            )
        )

        r_list = client.get(
            "/admin/ledger?event=config.updated&limit=10&offset=0",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_list.status_code == 200
        items = r_list.json()["items"]
        assert len(items) == 1
        assert items[0]["payload"]["apiKey"] == "[REDACTED]"
        assert items[0]["payload"]["enc_key_id"] == "k1"

        # Verify valid chain -> 200 and records ledger.verified
        r_ver = client.get(
            "/admin/ledger/verify",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_ver.status_code == 200
        assert r_ver.json()["valid"] is True
        assert any(row.event == "ledger.verified" for row in db.ledger)

        # Tamper a row -> verify reports valid=False
        db.ledger[0].payload["tampered"] = True
        r_tamper = client.get(
            "/admin/ledger/verify",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_tamper.status_code == 200
        assert r_tamper.json()["valid"] is False
        assert r_tamper.json()["reason"] == "hash_mismatch"

        # Timeout -> 503
        db.ledger[0].payload.pop("tampered")
        db.ledger[0].hash = compute_entry_hash(
            GENESIS_PREV_HASH,
            ts=db.ledger[0].ts,
            actor=db.ledger[0].actor,
            event=db.ledger[0].event,
            payload=db.ledger[0].payload,
        )
        db.timeout_on_verify = True
        assert (
            client.get(
                "/admin/ledger/verify",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 503
        )
        db.timeout_on_verify = False

        # DB failure -> 503
        db.fail_on_ledger = True
        assert (
            client.get(
                "/admin/ledger",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 503
        )
        assert (
            client.get(
                "/admin/ledger/verify",
                headers={"Authorization": f"Bearer {admin_tok}"},
            ).status_code
            == 503
        )


class TestRemediationRegressionSuites:
    """Regression tests for M5.4c-2 adversarial review findings."""

    def test_atomic_key_creation_and_revocation_rollback_on_audit_failure(self) -> None:
        app, db, _redis, _limiter, _ = _build_test_app()
        client = TestClient(app)
        admin_tok = _login(client, "admin@example.com", "admin-secret-pw")["access_token"]

        # 1. Audit failure during POST /admin/keys must roll back ApiKey creation
        db.fail_on_ledger = True
        r_fail = client.post(
            "/admin/keys",
            json={"tenant_id": "tenant-a", "role": "client"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_fail.status_code == 503
        assert len(db.keys) == 0

        # 2. Retry succeeds cleanly and audits without raw_key
        db.fail_on_ledger = False
        r_ok = client.post(
            "/admin/keys",
            json={"tenant_id": "tenant-a", "role": "client"},
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_ok.status_code == 201
        assert len(db.keys) == 1
        raw_key = r_ok.json()["raw_key"]
        assert all(raw_key not in str(e.payload) for e in db.ledger)

        # 3. Audit failure during revoke rolls back revoked=True
        key_id = r_ok.json()["id"]
        db.fail_on_ledger = True
        r_rev_fail = client.post(
            f"/admin/keys/{key_id}/revoke",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_rev_fail.status_code == 503
        assert db.keys[0].revoked is False

        # 4. Retry revoke succeeds
        db.fail_on_ledger = False
        r_rev_ok = client.post(
            f"/admin/keys/{key_id}/revoke",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r_rev_ok.status_code == 200
        assert db.keys[0].revoked is True

    def test_login_rate_limit_normalization_and_ip_spray_protection(self) -> None:
        app, _db, _redis, _limiter, _ = _build_test_app()
        app.state.login_rpm_limit = 2
        app.state.login_ip_rpm_limit = 4
        client = TestClient(app)

        # Casing & whitespace variants share the same normalized email bucket
        assert (
            client.post(
                "/admin/login", json={"email": "  Target@Example.COM ", "password": "pw"}
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/admin/login", json={"email": "target@example.com", "password": "pw"}
            ).status_code
            == 401
        )
        r_email_429 = client.post(
            "/admin/login", json={"email": "TARGET@example.com", "password": "pw"}
        )
        assert r_email_429.status_code == 429
        assert r_email_429.headers.get("Retry-After") == "30"

        # Different emails from the same IP hit the IP-only bucket (limit=4, 3 calls already made)
        assert (
            client.post(
                "/admin/login", json={"email": "other1@example.com", "password": "pw"}
            ).status_code
            == 401
        )
        r_ip_429 = client.post(
            "/admin/login", json={"email": "other2@example.com", "password": "pw"}
        )
        assert r_ip_429.status_code == 429
        assert r_ip_429.headers.get("Retry-After") == "30"

    def test_logout_enforces_session_family_ownership_and_idempotency(self) -> None:
        app, _db, _redis, _limiter, _ = _build_test_app()
        client = TestClient(app)

        s1 = _login(client, "admin@example.com", "admin-secret-pw")
        s2 = _login(client, "admin@example.com", "admin-secret-pw")
        other = _login(client, "viewer@example.com", "viewer-secret-pw")

        # Cross-user logout rejected
        assert (
            client.post(
                "/admin/logout",
                json={"refresh_token": other["refresh_token"]},
                headers={"Authorization": f"Bearer {s1['access_token']}"},
            ).status_code
            == 403
        )

        # Same-user different-session (family_id mismatch) rejected
        assert (
            client.post(
                "/admin/logout",
                json={"refresh_token": s2["refresh_token"]},
                headers={"Authorization": f"Bearer {s1['access_token']}"},
            ).status_code
            == 403
        )

        # Same-session logout succeeds and is idempotent
        assert (
            client.post(
                "/admin/logout",
                json={"refresh_token": s1["refresh_token"]},
                headers={"Authorization": f"Bearer {s1['access_token']}"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/admin/logout",
                json={"refresh_token": s1["refresh_token"]},
                headers={"Authorization": f"Bearer {s1['access_token']}"},
            ).status_code
            == 200
        )
        # s2 remains valid; s1 refresh is revoked
        assert (
            client.post("/admin/refresh", json={"refresh_token": s1["refresh_token"]}).status_code
            == 401
        )
        assert (
            client.post("/admin/refresh", json={"refresh_token": s2["refresh_token"]}).status_code
            == 200
        )

    def test_ledger_verify_snapshot_semantics(self) -> None:
        app, db, _redis, _limiter, _ = _build_test_app()
        client = TestClient(app)
        admin_tok = _login(client, "admin@example.com", "admin-secret-pw")["access_token"]

        pre_count = len(db.ledger)
        pre_head = db.ledger[-1].hash
        r1 = client.get(
            "/admin/ledger/verify",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["valid"] is True
        assert b1["count"] == pre_count
        assert b1["head_hash"] == pre_head

        # Second verify observes the ledger.verified entry appended by the first verify
        r2 = client.get(
            "/admin/ledger/verify",
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["count"] == pre_count + 1
        assert b2["head_hash"] != pre_head
