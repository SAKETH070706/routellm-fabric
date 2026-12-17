"""Day 4 integration tests: M1 + M2 + M4 + M5 wiring, HTTPException envelope, and M6 admin API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from routellm.gateway.main import app


def test_http_exception_returns_section_10_2_envelope() -> None:
    client = TestClient(app)
    resp = client.get("/admin/requests/nonexistent_id")
    assert resp.status_code == 404
    body = resp.json()
    assert "error" in body
    assert body["error"]["code"] == "HTTP_404"
    assert "request_id" in body["error"]


def test_day4_main_app_mounts_m2_m4_m5_and_admin_endpoints() -> None:
    client = TestClient(app)

    assert client.get("/admin/stats/summary").status_code == 200
    assert client.get("/admin/stats/timeseries").status_code == 200
    assert client.get("/admin/requests").status_code == 200

    health = client.get("/admin/models/health")
    assert health.status_code == 200
    assert len(health.json()) >= 7

    toggle = client.post("/admin/models/mock-s/toggle")
    assert toggle.status_code == 200
    assert toggle.json()["model_id"] == "mock-s"
    # Restore enabled state
    client.post("/admin/models/mock-s/toggle")

    cap = client.get("/admin/capability")
    assert cap.status_code == 200
    assert len(cap.json()) > 0

    assert client.get("/admin/drift").status_code == 200

    bench_run = client.post("/admin/benchmarks/run")
    assert bench_run.status_code == 200
    assert len(client.get("/admin/benchmarks").json()) >= 1
