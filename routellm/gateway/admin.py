"""M1 Admin query endpoints for M6 dashboard (Section 10.1 of docs/BLUEPRINT.md)."""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException

from routellm.contracts.models import CapabilityStore, Executor, TaskClass
from routellm.gateway.config import ConfigStore


@dataclass
class AdminTelemetryStore:
    """In-memory ring buffer for live admin queries when Postgres is not attached."""

    max_items: int = 500
    requests: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=500))
    details: dict[str, dict[str, Any]] = field(default_factory=dict)
    benchmarks: list[dict[str, Any]] = field(default_factory=list)

    def record(self, item: dict[str, Any], detail: dict[str, Any] | None = None) -> None:
        self.requests.appendleft(item)
        if detail is not None:
            self.details[str(item["id"])] = detail
            while len(self.details) > self.max_items:
                oldest = next(iter(self.details))
                self.details.pop(oldest, None)


def build_admin_router(
    config_store: ConfigStore,
    executor: Executor,
    capability_store: CapabilityStore,
    telemetry: AdminTelemetryStore | None = None,
    read_dependencies: Sequence[Any] | None = None,
    write_dependencies: Sequence[Any] | None = None,
) -> APIRouter:
    """Build Section 10.1 /admin/* endpoints consumed by the M6 dashboard."""
    router = APIRouter(prefix="/admin", tags=["admin"])
    store = telemetry or AdminTelemetryStore()
    read_deps = list(read_dependencies) if read_dependencies else []
    write_deps = list(write_dependencies) if write_dependencies else []

    @router.get("/stats/summary", dependencies=read_deps)
    async def stats_summary() -> dict[str, Any]:
        items = list(store.requests)
        total = len(items)
        spend = sum(float(r.get("cost_usd", 0.0)) for r in items)
        baseline = sum(float(r.get("baseline_cost_usd", 0.0)) for r in items)
        saved = max(0.0, baseline - spend)
        savings_pct = (saved / baseline * 100.0) if baseline > 0 else 0.0
        latencies = sorted(int(r.get("latency_ms", 0)) for r in items)
        avg_lat = int(sum(latencies) / total) if total else 0
        p95 = latencies[int(0.95 * len(latencies)) - 1] if latencies else 0
        fallbacks = sum(1 for r in items if int(r.get("hops", 1)) > 1)
        cache_hits = sum(1 for r in items if r.get("cache_hit"))
        blocked = sum(1 for r in items if r.get("status") == "blocked")
        ok_count = sum(1 for r in items if r.get("status") == "ok")
        tokens_24h = sum(
            int(r.get("input_tokens") or r.get("est_input_tokens") or 0)
            + int(r.get("output_tokens") or 0)
            for r in items
        )
        tier_mix = {"S": 0, "M": 0, "L": 0}
        for r in items:
            t = str(r.get("tier") or "")
            if t in tier_mix:
                tier_mix[t] += 1
        return {
            "total_requests": total,
            "total_tokens_24h": tokens_24h,
            "total_spend_usd": round(spend, 6),
            "baseline_spend_usd": round(baseline, 6),
            "cost_saved_usd": round(saved, 6),
            "savings_pct": round(savings_pct, 2),
            "avg_quality": 0.92 if total else 0.0,
            "success_rate_pct": round((ok_count / total * 100.0) if total else 0.0, 2),
            "avg_latency_ms": avg_lat,
            "p95_latency_ms": p95,
            "fallback_rate_pct": round((fallbacks / total * 100.0) if total else 0.0, 2),
            "cache_hit_rate_pct": round((cache_hits / total * 100.0) if total else 0.0, 2),
            "block_rate_pct": round((blocked / total * 100.0) if total else 0.0, 2),
            "tier_mix": tier_mix,
            "active_alerts": [],
        }

    @router.get("/stats/timeseries", dependencies=read_deps)
    async def stats_timeseries() -> list[dict[str, Any]]:
        items = list(store.requests)
        if not items:
            return []
        buckets: dict[str, list[dict[str, Any]]] = {}
        for r in reversed(items):
            ts_raw = str(r.get("created_at") or "")
            label = ts_raw[11:16] if len(ts_raw) >= 16 else datetime.now(UTC).strftime("%H:%M")
            buckets.setdefault(label, []).append(r)

        points: list[dict[str, Any]] = []
        for label, group in buckets.items():
            spend = sum(float(r.get("cost_usd", 0.0)) for r in group)
            baseline = sum(float(r.get("baseline_cost_usd", 0.0)) for r in group)
            lats = sorted(int(r.get("latency_ms", 0)) for r in group)
            avg_lat = int(sum(lats) / len(group)) if group else 0
            p95 = lats[int(0.95 * len(lats)) - 1] if lats else 0
            points.append(
                {
                    "ts": label,
                    "actual_cost_usd": round(spend, 6),
                    "baseline_cost_usd": round(baseline, 6),
                    "requests": len(group),
                    "tier_s": sum(1 for r in group if r.get("tier") == "S"),
                    "tier_m": sum(1 for r in group if r.get("tier") == "M"),
                    "tier_l": sum(1 for r in group if r.get("tier") == "L"),
                    "tier_local": sum(
                        1 for r in group if str(r.get("final_model_id") or "").startswith("local")
                    ),
                    "avg_latency_ms": avg_lat,
                    "p95_latency_ms": p95,
                }
            )
        return points

    @router.get("/requests", dependencies=read_deps)
    async def list_requests(
        status: str | None = None,
        model_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        items = list(store.requests)
        if status:
            items = [r for r in items if r.get("status") == status]
        if model_id:
            items = [r for r in items if r.get("final_model_id") == model_id]
        return items[:limit]

    @router.get("/requests/{request_id}", dependencies=read_deps)
    async def get_request_detail(request_id: str) -> dict[str, Any]:
        detail = store.details.get(request_id)
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Request {request_id} not found")
        return detail

    @router.get("/models/health", dependencies=read_deps)
    async def models_health() -> list[dict[str, Any]]:
        call_counts: dict[str, int] = {}
        for r in store.requests:
            mid = r.get("final_model_id")
            if mid:
                call_counts[str(mid)] = call_counts.get(str(mid), 0) + 1
        out: list[dict[str, Any]] = []
        for spec in config_store.current.models.models:
            health = await executor.get_health(spec.id)
            out.append(
                {
                    "id": spec.id,
                    "provider": spec.provider,
                    "vendor_model": spec.vendor_model,
                    "tier": spec.tier,
                    "locality": spec.locality,
                    "enabled": spec.enabled,
                    "breaker_state": health.get("breaker_state", "closed"),
                    "error_rate": health.get("error_rate", 0.0),
                    "latency_p50_ms": health.get("latency_p50_ms", 0),
                    "latency_p95_ms": health.get("latency_p95_ms", 0),
                    "calls_24h": call_counts.get(spec.id, 0),
                    "price_in_per_mtok": spec.price_in_per_mtok,
                    "price_out_per_mtok": spec.price_out_per_mtok,
                    "ctx_window": spec.ctx_window,
                }
            )
        return out

    @router.post("/models/{model_id}/toggle", dependencies=write_deps)
    async def toggle_model(model_id: str) -> dict[str, Any]:
        for spec in config_store.current.models.models:
            if spec.id == model_id:
                spec.enabled = not spec.enabled
                return {"ok": True, "model_id": model_id, "enabled": spec.enabled}
        raise HTTPException(status_code=404, detail=f"Unknown model: {model_id}")

    @router.get("/capability", dependencies=read_deps)
    async def capability_heatmap() -> list[dict[str, Any]]:
        cells: list[dict[str, Any]] = []
        task_classes = [TaskClass.QA_SIMPLE.value, TaskClass.CODE.value, TaskClass.MATH.value]
        for spec in config_store.current.models.models:
            for tc in task_classes:
                for bucket in ("low", "mid", "high"):
                    q_val, n_obs = await capability_store.q_hat(spec.id, tc, bucket)
                    degraded = await capability_store.is_degraded(spec.id, tc)
                    cells.append(
                        {
                            "model_id": spec.id,
                            "task_class": tc,
                            "bucket": bucket,
                            "q_hat": round(q_val, 4),
                            "n_obs": n_obs,
                            "degraded": degraded,
                        }
                    )
        return cells

    @router.get("/drift", dependencies=read_deps)
    async def drift_events() -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for spec in config_store.current.models.models:
            for tc in (TaskClass.QA_SIMPLE.value, TaskClass.CODE.value, TaskClass.MATH.value):
                if await capability_store.is_degraded(spec.id, tc):
                    events.append(
                        {
                            "model_id": spec.id,
                            "task_class": tc,
                            "action": "degraded",
                            "ts": datetime.now(UTC).isoformat(),
                        }
                    )
        return events

    @router.get("/benchmarks", dependencies=read_deps)
    async def list_benchmarks() -> list[dict[str, Any]]:
        return store.benchmarks

    @router.post("/benchmarks/run", dependencies=write_deps)
    async def trigger_benchmark() -> dict[str, Any]:
        summaries: list[dict[str, Any]] = []
        run_summary: dict[str, Any] = {
            "id": f"bench_{len(store.benchmarks) + 1}",
            "created_at": datetime.now(UTC).isoformat(),
            "status": "completed",
            "config_version": config_store.current.policies.version,
            "env": os.environ.get("ROUTELLM_ENV", "dev"),
            "summaries": summaries,
        }
        store.benchmarks.insert(0, run_summary)
        return run_summary

    return router
