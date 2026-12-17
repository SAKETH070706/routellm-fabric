"""Deterministic offline unit tests for M5.2 RedisBudgetGuard and RedisRateLimiter.

Note: _InMemoryRedisDouble validates Python wrapper logic, hash-tag consistency,
state transitions, and fail-closed behavior offline without a live Redis server.
Actual Redis Lua engine tests reside in test_redis_lua_integration.py (gated by REDIS_URL).
"""

from __future__ import annotations

import asyncio
import fnmatch
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import MovedError

from routellm.security.budget import (
    BUDGET_BURN_RATIO,
    BUDGET_DISCREPANCIES,
    BUDGET_OVERRUNS,
    CORRUPTED_STATE_TOTAL,
    HELD_RECONCILE_ABORTED,
    MISSING_RES_SETTLEMENTS,
    BudgetLimits,
    RebuildAbortedError,
    RebuildContentionError,
    RebuildDrainTimeoutError,
    RedisBudgetGuard,
    _ScopeKeys,
    encode_key_component,
    format_utc_day,
)
from routellm.security.ratelimit import RedisRateLimiter, RedisSpendVelocityStore

_HASH_TAG_RE = re.compile(r"\{([^{}]+)\}")


def _extract_hash_tag(key: str) -> str | None:
    m = _HASH_TAG_RE.search(key)
    return m.group(1) if m else None


@dataclass
class _FakeSessionResult:
    rows: list[tuple[Any, ...]]

    def all(self) -> list[tuple[Any, ...]]:
        return self.rows


class _FakeAsyncSession:
    def __init__(
        self,
        hop_rows: list[tuple[Any, ...]] | None = None,
        req_rows: list[tuple[Any, ...]] | None = None,
    ) -> None:
        self._hop_rows = hop_rows or []
        self._req_rows = req_rows or []
        self._call = 0

    async def execute(self, _stmt: Any) -> _FakeSessionResult:
        self._call += 1
        if self._call % 2 == 1:
            return _FakeSessionResult(self._hop_rows)
        return _FakeSessionResult(self._req_rows)


class _InMemoryRedisDouble:
    """In-memory async Redis double enforcing single-slot hash tags and Lua contracts."""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.sets: dict[str, set[str]] = {}
        self.raise_on_call: Exception | None = None
        self.delay_s: float = 0.0
        self.sparse_empty_pages: int = 0
        self.cluster_node: str | None = "node_a"
        self.cluster_nodes_info: dict[str, dict[str, Any]] = {"node_a": {"slots": [[0, 16383]]}}
        self.on_before_merge_hook: Any | None = None
        self.on_before_reconcile_init_hook: Any | None = None
        self.on_before_reconcile_scan_hook: Any | None = None
        self.on_before_settle_hook: Any | None = None
        self.on_after_hscan_hook: Any | None = None
        self.settle_call_statuses: list[str] = []
        self.fail_zadd_tenants: bool = False

    def _check_fault(self) -> None:
        if self.raise_on_call is not None:
            raise self.raise_on_call

    async def _maybe_delay(self) -> None:
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)

    def get_node_from_key(self, _key: str) -> str | None:
        return self.cluster_node

    async def cluster_nodes(self) -> dict[str, dict[str, Any]]:
        self._check_fault()
        return self.cluster_nodes_info

    async def get(self, key: str) -> bytes | None:
        self._check_fault()
        await self._maybe_delay()
        v = self.kv.get(key)
        return None if v is None else v.encode("utf-8")

    async def set(self, key: str, value: Any, ex: int | None = None, nx: bool = False) -> bool:
        self._check_fault()
        await self._maybe_delay()
        if nx and key in self.kv:
            return False
        self.kv[key] = str(value)
        self.ttls[key] = ex
        return True

    async def exists(self, key: str) -> int:
        self._check_fault()
        return 1 if (key in self.kv or key in self.hashes or key in self.zsets) else 0

    async def delete(self, *keys: str) -> int:
        self._check_fault()
        count = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                self.ttls.pop(k, None)
                count += 1
            if k in self.hashes:
                del self.hashes[k]
                self.ttls.pop(k, None)
                count += 1
            if k in self.sets:
                del self.sets[k]
                self.ttls.pop(k, None)
                count += 1
        return count

    async def ttl(self, key: str) -> int:
        if key not in self.kv and key not in self.hashes and key not in self.zsets:
            return -2
        t = self.ttls.get(key)
        return -1 if t is None else t

    async def hget(self, key: str, field_name: str) -> bytes | None:
        self._check_fault()
        h = self.hashes.get(key, {})
        v = h.get(field_name)
        return None if v is None else v.encode("utf-8")

    async def hset(self, key: str, field_name: str, value: Any) -> int:
        self._check_fault()
        h = self.hashes.setdefault(key, {})
        is_new = 0 if field_name in h else 1
        h[field_name] = str(value)
        return is_new

    async def hexists(self, key: str, field_name: str) -> bool:
        self._check_fault()
        return field_name in self.hashes.get(key, {})

    async def hlen(self, key: str) -> int:
        self._check_fault()
        return len(self.hashes.get(key, {}))

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        self._check_fault()
        return {k.encode(): v.encode() for k, v in self.hashes.get(key, {}).items()}

    async def hmget(self, key: str, fields: list[str]) -> list[bytes | None]:
        self._check_fault()
        h = self.hashes.get(key, {})
        return [None if f not in h else h[f].encode("utf-8") for f in fields]

    async def hscan(
        self, key: str, cursor: int = 0, count: int = 100
    ) -> tuple[int, dict[bytes, bytes]]:
        self._check_fault()
        if self.on_after_hscan_hook is not None:
            await self.on_after_hscan_hook(key, cursor)
        if self.sparse_empty_pages > 0:
            self.sparse_empty_pages -= 1
            return (cursor + 1 if cursor >= 0 else 1), {}
        items = list(self.hashes.get(key, {}).items())
        if not items:
            return 0, {}
        start = cursor if cursor < len(items) else 0
        chunk = items[start : start + count]
        next_c = start + count
        if next_c >= len(items):
            next_c = 0
        return next_c, {k.encode(): v.encode() for k, v in chunk}

    async def zadd(self, key: str, mapping: dict[str, float], gt: bool = False) -> int:
        self._check_fault()
        if self.fail_zadd_tenants and key == "res_exp:tenants_z":
            raise RedisConnectionError("zadd failure")
        z = self.zsets.setdefault(key, {})
        added = 0
        for m, score in mapping.items():
            if m not in z:
                z[m] = float(score)
                added += 1
            elif not gt or float(score) > z[m]:
                z[m] = float(score)
        return added

    async def zcard(self, key: str) -> int:
        self._check_fault()
        return len(self.zsets.get(key, {}))

    async def zscore(self, key: str, member: str) -> float | None:
        self._check_fault()
        return self.zsets.get(key, {}).get(member)

    async def zrem(self, key: str, *members: str) -> int:
        self._check_fault()
        z = self.zsets.get(key, {})
        rem = 0
        for m in members:
            if m in z:
                del z[m]
                rem += 1
        return rem

    async def zrangebyscore(
        self, key: str, min_s: Any, max_s: Any, start: int = 0, num: int = 200
    ) -> list[bytes]:
        self._check_fault()
        lo = -math.inf if str(min_s) == "-inf" else float(min_s)
        hi = math.inf if str(max_s) == "+inf" else float(max_s)
        matched = sorted(
            (s, m) for m, s in self.zsets.get(key, {}).items() if lo <= s <= hi
        )
        return [m.encode("utf-8") for _, m in matched[start : start + num]]

    async def zscan(
        self, key: str, cursor: int = 0, count: int = 100, **_kwargs: Any
    ) -> tuple[int, list[tuple[bytes, float]]]:
        self._check_fault()
        items = list(self.zsets.get(key, {}).items())
        if not items:
            return 0, []
        start = cursor if cursor < len(items) else 0
        chunk = items[start : start + count]
        next_c = start + count
        if next_c >= len(items):
            next_c = 0
        return next_c, [(m.encode("utf-8"), s) for m, s in chunk]

    async def scan(
        self, cursor: int = 0, match: str = "*", count: int = 200, **_kwargs: Any
    ) -> tuple[int, list[bytes]]:
        self._check_fault()
        if self.on_before_reconcile_scan_hook is not None:
            await self.on_before_reconcile_scan_hook()
        matched = sorted(k for k in self.kv if fnmatch.fnmatchcase(k, match))
        if not matched:
            return 0, []
        chunk = matched[cursor : cursor + count]
        next_c = cursor + count
        if next_c >= len(matched):
            next_c = 0
        return next_c, [k.encode("utf-8") for k in chunk]

    def register_script(self, script_src: str) -> Any:
        async def _runner(keys: list[str], args: list[Any]) -> Any:
            self._check_fault()
            await self._maybe_delay()
            # Assert Redis Cluster hash-slot safety for every multi-key Lua script
            if len(keys) > 1:
                tags = {_extract_hash_tag(k) for k in keys}
                assert None not in tags and len(tags) == 1, f"CROSSSLOT keys: {keys}"
            return await self._exec_script(script_src, keys, args)

        return _runner

    def _parse_int(self, raw: Any) -> int | None:
        if raw is None:
            return None
        s = str(raw)
        if not s.isdigit():
            return None
        n = int(s)
        if n < 0 or n > 1_000_000_000_000_000:
            return None
        return n

    def _parse_day(self, raw: Any) -> str | None:
        s = str(raw)
        if len(s) != 8 or not s.isdigit():
            return None
        try:
            dt = datetime.strptime(s, "%Y%m%d").date()
        except ValueError:
            return None
        if not (2000 <= dt.year <= 2099):
            return None
        return s

    async def _exec_script(self, src: str, keys: list[str], args: list[Any]) -> Any:
        if "HELD_SUSPECT_FAIL_CLOSED" in src:
            return self._sim_reserve(keys, args)
        if "FALLBACK_SETTLED" in src:
            if self.on_before_settle_hook is not None:
                await self.on_before_settle_hook(keys, args)
            out = self._sim_settle(keys, args)
            st = out[1].decode("utf-8") if isinstance(out[1], bytes) else str(out[1])
            self.settle_call_statuses.append(st)
            return out
        if "NOT_EXPIRED" in src:
            return self._sim_reap_item(keys, args)
        if "ZSCORE" in src and "ZREM" in src and keys and keys[0] == "res_exp:tenants_z":
            return self._sim_tenant_cleanup(keys, args)
        if "routed_spend_total" in keys[0]:
            return self._sim_record_routed_judge(keys, args)
        if "ALREADY_PRESENT" in src and "STARTED" in src:
            return self._sim_rebuild_init(keys, args)
        if "HEARTBEAT_OK" in src:
            return self._sim_rebuild_heartbeat(keys, args)
        if "batch_sum" in src:
            return self._sim_rebuild_scan_batch(keys, args)
        if "SCANS_DONE" in src and len(keys) == 3:
            return self._sim_rebuild_mark_scans_done(keys, args)
        if "STALE_BATCH" in src and "HDEL" in src and "target == 0" in src:
            if self.on_before_merge_hook is not None:
                await self.on_before_merge_hook()
            return self._sim_rebuild_merge_agg(keys, args)
        if "STALE_BATCH" in src:
            if self.on_before_merge_hook is not None:
                await self.on_before_merge_hook()
            return self._sim_rebuild_merge_hop(keys, args)
        if "MORE_LIVE_ITEMS" in src:
            return self._sim_rebuild_finalize(keys, args)
        if "LOCKED" in src and "cutoff" in src:
            if self.on_before_reconcile_init_hook is not None:
                await self.on_before_reconcile_init_hook()
            return self._sim_reconcile_held_init(keys, args)
        if "ZSCORE" in src and "SADD" in src:
            return self._sim_reconcile_held_scan(keys, args)
        if "pruned" in src:
            return self._sim_reconcile_held_prune(keys, args)
        if "final_held" in src:
            return self._sim_reconcile_held_finish(keys, args)
        if "KEYS[1], KEYS[2], KEYS[3], KEYS[4], KEYS[5]" in src and len(keys) == 5:
            return self._sim_reconcile_held_abort(keys, args)
        if "REBUILD_ACTIVE" in src and "discrepancy" in src:
            return self._sim_reconcile_db_hop(keys, args)
        if "ACTIVE_HOLDS_PRESENT" in src:
            return self._sim_reconcile_db_agg(keys, args)
        if "RPM_EXCEEDED" in src:
            return self._sim_rl_consume(keys, args)
        if "CONCURRENCY_EXCEEDED" in src:
            return self._sim_conc_acquire(keys, args)
        if "LEASE_EXPIRED" in src:
            return self._sim_conc_renew(keys, args)
        if "COLD_START" in src:
            return self._sim_velocity(keys, args)
        raise AssertionError(f"Unknown Lua script: {src[:80]}")

    def _sim_reserve(self, keys: list[str], args: list[Any]) -> list[Any]:
        usd = self._parse_int(args[0])
        daily_cap = self._parse_int(args[1])
        req_cap = self._parse_int(args[2])
        day = self._parse_day(args[3])
        item_k = str(args[4])
        orig_exp = self._parse_int(args[5])
        if None in (usd, daily_cap, req_cap, day, orig_exp) or ":" not in item_k:
            return [0, b"INVALID_INPUT", 0, 0]
        assert usd is not None and daily_cap is not None and req_cap is not None and day is not None
        if keys[15] in self.kv:
            return [0, b"HELD_SUSPECT_FAIL_CLOSED", 0, 0]
        if (
            keys[12] in self.kv
            or len(self.hashes.get(keys[13], {})) > 0
            or len(self.hashes.get(keys[14], {})) > 0
        ):
            return [0, b"SPEND_REBUILD_IN_PROGRESS", 0, 0]
        if keys[5] not in self.kv and (keys[6] in self.hashes or keys[7] in self.hashes):
            return [0, b"SPEND_REBUILD_REQUIRED", 0, 0]

        held = self._parse_int(self.kv.get(keys[2], "0"))
        spent = self._parse_int(self.kv.get(keys[5], "0"))
        rt = self._parse_int(self.kv.get(keys[3], "0"))
        act = self._parse_int(self.kv.get(keys[4], "0"))
        ep = self._parse_int(self.kv.get(keys[9], "0"))
        if None in (held, spent, rt, act, ep):
            return [0, b"CORRUPTED_STATE", 0, 0]
        assert held is not None and spent is not None and rt is not None and ep is not None

        if keys[0] in self.kv:
            parts = self.kv[keys[0]].split(":")
            if len(parts) != 4 or self._parse_int(parts[0]) is None:
                return [0, b"CORRUPTED_STATE", spent, held]
            return [1, b"IDEMPOTENT", spent, held]
        if keys[1] in self.kv:
            tparts = self.kv[keys[1]].split(":")
            if len(tparts) != 3 or tparts[0] not in ("settled", "reaped"):
                return [0, b"CORRUPTED_STATE", spent, held]
            return [0, b"ALREADY_TERMINATED", spent, held]

        if rt + usd > req_cap:
            return [0, b"PER_REQUEST_CAP", spent, held]
        if spent + held + usd > daily_cap:
            return [0, b"DAILY_BUDGET_CAP", spent, held]

        new_ep = ep + 1
        self.kv[keys[9]] = str(new_ep)
        self.kv[keys[2]] = str(held + usd)
        self.kv[keys[3]] = str(rt + usd)
        self.ttls[keys[3]] = None
        self.kv[keys[4]] = str(act + 1)
        self.ttls[keys[4]] = None
        self.kv[keys[0]] = f"{usd}:{day}:{new_ep}:{orig_exp}"
        self.ttls[keys[0]] = None
        self.zsets.setdefault(keys[8], {})[item_k] = float(orig_exp)
        if keys[10] in self.kv:
            self.kv[keys[11]] = str(int(self.kv.get(keys[11], "0")) + usd)
        return [1, b"RESERVED", spent, held + usd]

    def _is_day_rebuilding(self, keys: list[str], b: int) -> bool:
        return (
            keys[b + 3] in self.kv
            or len(self.hashes.get(keys[b + 4], {})) > 0
            or len(self.hashes.get(keys[b + 5], {})) > 0
            or (
                keys[b] not in self.kv
                and (keys[b + 1] in self.hashes or keys[b + 2] in self.hashes)
            )
        )

    def _sim_settle(self, keys: list[str], args: list[Any]) -> list[Any]:
        actual = self._parse_int(args[0])
        hop_s = str(args[1])
        item_k = str(args[2])
        cur_day = self._parse_day(args[3])
        enc_req = str(args[4])
        adj_day = self._parse_day(args[5])
        peeked_agg_day = self._parse_day(args[6])
        peeked_res_day = self._parse_day(args[7])
        if (
            actual is None
            or cur_day is None
            or adj_day is None
            or peeked_agg_day is None
            or peeked_res_day is None
            or not enc_req
        ):
            return [0, b"INVALID_INPUT", 0, b"", 0, 0, 0]

        held = self._parse_int(self.kv.get(keys[2], "0"))
        rt = self._parse_int(self.kv.get(keys[3], "0"))
        act = self._parse_int(self.kv.get(keys[4], "0"))
        sp_res = self._parse_int(self.kv.get(keys[12], "0"))
        sp_cur = self._parse_int(self.kv.get(keys[18], "0"))
        sp_adj = self._parse_int(self.kv.get(keys[24], "0"))
        sp_agg = self._parse_int(self.kv.get(keys[30], "0"))
        if None in (held, rt, act, sp_res, sp_cur, sp_adj, sp_agg):
            return [0, b"CORRUPTED_STATE", 0, cur_day.encode(), 0, 0, 0]
        assert held is not None and rt is not None and act is not None

        prev_req_raw = self.hashes.get(keys[5], {}).get(hop_s)
        prev_req = None if prev_req_raw is None else self._parse_int(prev_req_raw)
        if prev_req_raw is not None and prev_req is None:
            return [0, b"CORRUPTED_STATE", 0, cur_day.encode(), 0, 0, 0]

        agg_raw = self.kv.get(keys[6])
        prev_agg, agg_day = 0, cur_day
        if agg_raw is not None:
            ap = agg_raw.split(":")
            if len(ap) != 2 or self._parse_int(ap[0]) is None or self._parse_day(ap[1]) is None:
                return [0, b"CORRUPTED_STATE", 0, cur_day.encode(), 0, 0, 0]
            prev_agg, agg_day = int(ap[0]), ap[1]

        def bundle_for_day(d: str) -> int:
            if d == cur_day:
                return 18
            if d == adj_day:
                return 24
            return 12

        res_val = self.kv.get(keys[0])
        tomb = self.kv.get(keys[1])
        prev_log_cur_raw = self.hashes.get(keys[19], {}).get(item_k)
        prev_log_adj_raw = self.hashes.get(keys[25], {}).get(item_k)

        resolved_hop_day = cur_day
        if res_val is not None:
            resolved_hop_day = res_val.split(":")[1]
        elif tomb is not None:
            resolved_hop_day = tomb.split(":")[2]
        elif prev_log_cur_raw is not None:
            resolved_hop_day = cur_day
        elif prev_log_adj_raw is not None:
            resolved_hop_day = adj_day

        if resolved_hop_day != peeked_res_day:
            return [0, b"RETRY_KEYS", 0, cur_day.encode(), 0, 0, 0]
        if agg_raw is not None and agg_day != peeked_agg_day:
            return [0, b"RETRY_KEYS", 0, cur_day.encode(), 0, 0, 0]

        if res_val is None and tomb is not None:
            tp = tomb.split(":")
            if len(tp) == 3 and tp[0] == "settled" and int(tp[1]) == actual:
                b_ref = bundle_for_day(tp[2])
                sp_ref = int(self.kv.get(keys[b_ref], "0"))
                return [1, b"ALREADY_SETTLED", 0, tp[2].encode(), actual, sp_ref, held]
        fallback_conflict_day: str | None = None
        if res_val is None and tomb is None:
            if prev_log_cur_raw is not None:
                if int(prev_log_cur_raw) == actual:
                    return [1, b"ALREADY_SETTLED", 0, cur_day.encode(), actual, sp_cur, held]
                fallback_conflict_day = cur_day
            elif prev_log_adj_raw is not None:
                if int(prev_log_adj_raw) == actual:
                    return [1, b"ALREADY_SETTLED", 0, adj_day.encode(), actual, sp_adj, held]
                fallback_conflict_day = adj_day

        target_day = fallback_conflict_day or cur_day
        hp_b = bundle_for_day(target_day)
        r_rel = 0
        overrun = 0
        base_status = (
            "CONFLICT_CORRECTED" if fallback_conflict_day is not None else "FALLBACK_SETTLED"
        )

        if res_val is not None:
            rp = res_val.split(":")
            r_res, target_day, created_ep = int(rp[0]), rp[1], int(rp[2])
            hp_b = bundle_for_day(target_day)
            r_rel = r_res
            overrun = max(0, actual - r_res)
            base_status = "SETTLED"
            held = max(0, held - r_res)
            self.kv[keys[2]] = str(held)
            if act > 1:
                act -= 1
                self.kv[keys[4]] = str(act)
            else:
                act = 0
                self.kv.pop(keys[4], None)
            if keys[9] in self.kv:
                cutoff = int(self.kv[keys[9]])
                if created_ep > cutoff or item_k in self.sets.get(keys[10], set()):
                    self.kv[keys[11]] = str(int(self.kv.get(keys[11], "0")) - r_res)
            del self.kv[keys[0]]
            self.zsets.get(keys[7], {}).pop(item_k, None)
        elif tomb is not None:
            tp = tomb.split(":")
            t_st, t_meta, target_day = tp[0], int(tp[1]), tp[2]
            hp_b = bundle_for_day(target_day)
            overrun = max(0, actual - t_meta)
            base_status = "LATE_SETTLED" if t_st == "reaped" else "CONFLICT_CORRECTED"

        spend_k, log_k, live_buf_k = keys[hp_b], keys[hp_b + 1], keys[hp_b + 4]

        delta_req = actual if prev_req is None else actual - prev_req
        absorb = min(prev_agg, delta_req) if (prev_agg > 0 and delta_req > 0) else 0
        self.hashes.setdefault(keys[5], {})[hop_s] = str(actual)
        rt = max(0, rt - r_rel + delta_req - absorb)
        self.kv[keys[3]] = str(rt)
        new_agg = prev_agg - absorb
        if new_agg <= 0:
            self.kv.pop(keys[6], None)
        else:
            self.kv[keys[6]] = f"{new_agg}:{agg_day}"

        ttl_target = 604800 if act <= 0 else None
        self.ttls[keys[3]] = ttl_target
        self.ttls[keys[5]] = ttl_target
        if new_agg > 0:
            self.ttls[keys[6]] = ttl_target

        d_status = "APPLIED"
        if self._is_day_rebuilding(keys, hp_b):
            self.hashes.setdefault(live_buf_k, {})[item_k] = str(actual)
            self.ttls[live_buf_k] = None
            d_status = "BUFFERED"
        else:
            h_log = self.hashes.setdefault(log_k, {})
            if item_k not in h_log:
                h_log[item_k] = str(actual)
                self.kv[spend_k] = str(int(self.kv.get(spend_k, "0")) + actual)
            elif int(h_log[item_k]) != actual:
                prev_d = int(h_log[item_k])
                h_log[item_k] = str(actual)
                self.kv[spend_k] = str(max(0, int(self.kv.get(spend_k, "0")) + (actual - prev_d)))
                d_status = "CONFLICT_CORRECTED"
            self.ttls[log_k] = 604800
            self.ttls[spend_k] = 604800

        if absorb > 0:
            if self._is_day_rebuilding(keys, 30):
                self.hashes.setdefault(keys[35], {})[enc_req] = str(new_agg)
                self.ttls[keys[35]] = None
            else:
                agg_h = self.hashes.setdefault(keys[32], {})
                prev_agg_l = int(agg_h.get(enc_req, "0"))
                if new_agg == 0:
                    agg_h.pop(enc_req, None)
                else:
                    agg_h[enc_req] = str(new_agg)
                    self.ttls[keys[32]] = 604800
                self.kv[keys[30]] = str(
                    max(0, int(self.kv.get(keys[30], "0")) + (new_agg - prev_agg_l))
                )
                self.ttls[keys[30]] = 604800

        self.kv[keys[1]] = f"settled:{actual}:{target_day}"
        self.ttls[keys[1]] = 604800
        self.kv[keys[8]] = str(int(self.kv.get(keys[8], "0")) + 1)
        final_st = "CONFLICT_CORRECTED" if d_status == "CONFLICT_CORRECTED" else base_status
        final_sp = int(self.kv.get(spend_k, "0"))
        return [1, final_st.encode(), overrun, target_day.encode(), actual, final_sp, held]

    def _sim_reap_item(self, keys: list[str], args: list[Any]) -> list[Any]:
        item_k, now_ts = str(args[0]), int(args[1])
        res_val = self.kv.get(keys[0])
        if res_val is None:
            self.zsets.get(keys[7], {}).pop(item_k, None)
            return [0, b"NOT_FOUND"]
        rp = res_val.split(":")
        r, day, created_ep, orig_exp = int(rp[0]), rp[1], int(rp[2]), int(rp[3])
        if orig_exp > now_ts:
            return [0, b"NOT_EXPIRED"]
        held = max(0, int(self.kv.get(keys[2], "0")) - r)
        self.kv[keys[2]] = str(held)
        rt = max(0, int(self.kv.get(keys[3], "0")) - r)
        self.kv[keys[3]] = str(rt)
        act = int(self.kv.get(keys[4], "1"))
        if act > 1:
            self.kv[keys[4]] = str(act - 1)
            self.ttls[keys[3]] = None
            self.ttls[keys[5]] = None
        else:
            self.kv.pop(keys[4], None)
            self.ttls[keys[3]] = 604800
            if keys[5] in self.hashes:
                self.ttls[keys[5]] = 604800
            if keys[6] in self.kv:
                self.ttls[keys[6]] = 604800
        if keys[9] in self.kv:
            cutoff = int(self.kv[keys[9]])
            if created_ep > cutoff or item_k in self.sets.get(keys[10], set()):
                self.kv[keys[11]] = str(int(self.kv.get(keys[11], "0")) - r)
        del self.kv[keys[0]]
        self.zsets.get(keys[7], {}).pop(item_k, None)
        self.kv[keys[1]] = f"reaped:{r}:{day}"
        self.ttls[keys[1]] = 604800
        self.kv[keys[8]] = str(int(self.kv.get(keys[8], "0")) + 1)
        return [1, b"REAPED"]

    def _sim_tenant_cleanup(self, keys: list[str], args: list[Any]) -> int:
        z = self.zsets.get(keys[0], {})
        cur = z.get(str(args[0]))
        if cur is not None and cur <= float(args[1]):
            del z[str(args[0])]
            return 1
        return 0

    def _sim_record_routed_judge(self, keys: list[str], args: list[Any]) -> list[Any]:
        gkey, actual = str(args[0]), int(args[1])
        tot = int(self.kv.get(keys[0], "0"))
        h = self.hashes.setdefault(keys[1], {})
        if gkey not in h:
            h[gkey] = str(actual)
            self.kv[keys[0]] = str(tot + actual)
            return [1, actual]
        prev = int(h[gkey])
        if prev != actual:
            h[gkey] = str(actual)
            self.kv[keys[0]] = str(max(0, tot + (actual - prev)))
            return [1, actual - prev]
        return [0, 0]

    def _sim_rebuild_init(self, keys: list[str], args: list[Any]) -> list[Any]:
        if keys[0] in self.kv:
            return [0, b"ALREADY_PRESENT", b""]
        has_data = (
            keys[1] in self.hashes
            or keys[2] in self.hashes
            or len(self.hashes.get(keys[7], {})) > 0
            or len(self.hashes.get(keys[8], {})) > 0
        )
        if not has_data:
            return [0, b"NO_LOG", b""]
        if keys[3] in self.kv:
            return [0, b"LOCKED", b""]
        gen = int(self.kv.get(keys[4], "0")) + 1
        self.kv[keys[4]] = str(gen)
        tg = f"{args[0]}:{gen}"
        self.kv[keys[3]] = tg
        self.ttls[keys[3]] = 30
        self.kv.pop(keys[6], None)
        self.kv[keys[5]] = "0"
        self.ttls[keys[5]] = 120
        return [1, b"STARTED", tg.encode()]

    def _sim_rebuild_heartbeat(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        self.ttls[keys[0]] = 30
        if keys[1] in self.kv:
            self.ttls[keys[1]] = 120
        if self.kv.get(keys[2]) == str(args[0]):
            self.ttls[keys[2]] = 120
        return [1, b"HEARTBEAT_OK"]

    def _sim_rebuild_scan_batch(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        cur = int(self.kv.get(keys[1], "0"))
        bsum = sum(int(x) for x in args[1:])
        self.ttls[keys[0]] = 30
        self.kv[keys[1]] = str(cur + bsum)
        self.ttls[keys[1]] = 120
        return [1, bsum]

    def _sim_rebuild_mark_scans_done(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        self.kv[keys[1]] = str(args[0])
        self.ttls[keys[1]] = 120
        self.ttls[keys[0]] = 30
        return [1, b"SCANS_DONE"]

    def _sim_rebuild_merge_hop(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        if self.kv.get(keys[4]) != str(args[0]):
            return [0, b"SCANS_INCOMPLETE"]
        shadow = int(self.kv[keys[1]])
        seen: set[str] = set()
        parsed: list[tuple[str, int]] = []
        running = shadow
        for i in range(1, len(args), 2):
            k_s, exp_raw = str(args[i]), str(args[i + 1])
            if k_s in seen or ":" not in k_s or self._parse_int(exp_raw) is None:
                return [0, b"INVALID_INPUT"]
            seen.add(k_s)
            cur_buf = self.hashes.get(keys[3], {}).get(k_s)
            if cur_buf is None or cur_buf != exp_raw:
                return [0, b"STALE_BATCH"]
            prev = int(self.hashes.get(keys[2], {}).get(k_s, "0"))
            running += int(exp_raw) - prev
            parsed.append((k_s, int(exp_raw)))
        for k_s, val in parsed:
            self.hashes.setdefault(keys[2], {})[k_s] = str(val)
            self.hashes.get(keys[3], {}).pop(k_s, None)
        self.kv[keys[1]] = str(running)
        return [1, len(self.hashes.get(keys[3], {}))]

    def _sim_rebuild_merge_agg(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        if self.kv.get(keys[4]) != str(args[0]):
            return [0, b"SCANS_INCOMPLETE"]
        shadow = int(self.kv[keys[1]])
        seen: set[str] = set()
        parsed: list[tuple[str, int]] = []
        running = shadow
        for i in range(1, len(args), 2):
            enc_req, exp_raw = str(args[i]), str(args[i + 1])
            if enc_req in seen or ":" in enc_req or self._parse_int(exp_raw) is None:
                return [0, b"INVALID_INPUT"]
            seen.add(enc_req)
            cur_buf = self.hashes.get(keys[3], {}).get(enc_req)
            if cur_buf is None or cur_buf != exp_raw:
                return [0, b"STALE_BATCH"]
            prev = int(self.hashes.get(keys[2], {}).get(enc_req, "0"))
            running += int(exp_raw) - prev
            parsed.append((enc_req, int(exp_raw)))
        for enc_req, val in parsed:
            h = self.hashes.setdefault(keys[2], {})
            if val == 0:
                h.pop(enc_req, None)
            else:
                h[enc_req] = str(val)
            self.hashes.get(keys[3], {}).pop(enc_req, None)
        self.kv[keys[1]] = str(running)
        return [1, len(self.hashes.get(keys[3], {}))]

    def _sim_rebuild_finalize(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        if self.kv.get(keys[7]) != str(args[0]):
            return [0, b"SCANS_INCOMPLETE"]
        if len(self.hashes.get(keys[5], {})) > 0 or len(self.hashes.get(keys[6], {})) > 0:
            return [0, b"MORE_LIVE_ITEMS"]
        fin = int(self.kv.get(keys[1], "0"))
        self.kv[keys[2]] = str(fin)
        self.ttls[keys[2]] = 604800
        for dk in (keys[0], keys[1], keys[5], keys[6], keys[7]):
            self.kv.pop(dk, None)
            self.hashes.pop(dk, None)
        return [1, fin]

    def _sim_reconcile_held_init(self, keys: list[str], args: list[Any]) -> list[Any]:
        if keys[1] in self.kv:
            return [0, b"LOCKED"]
        self.kv[keys[1]] = str(args[0])
        cutoff = int(self.kv.get(keys[0], "0")) + 1
        self.kv[keys[0]] = str(cutoff)
        self.kv[keys[2]] = str(cutoff)
        self.kv[keys[3]] = "0"
        self.kv[keys[4]] = "0"
        self.sets.pop(keys[5], None)
        return [1, cutoff]

    def _sim_reconcile_held_scan(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        cutoff = int(self.kv[keys[1]])
        shadow = int(self.kv[keys[2]])
        added = 0
        seen_set = self.sets.setdefault(keys[3], set())
        z = self.zsets.setdefault(keys[4], {})
        for idx, rk in enumerate(keys[5:]):
            item_k = str(args[idx + 1])
            val = self.kv.get(rk)
            if val is not None:
                rp = val.split(":")
                r, ep, orig_exp = int(rp[0]), int(rp[2]), int(rp[3])
                if item_k not in z:
                    z[item_k] = float(orig_exp)
                if ep <= cutoff and item_k not in seen_set:
                    seen_set.add(item_k)
                    added += r
        self.kv[keys[2]] = str(shadow + added)
        return [1, added]

    def _sim_reconcile_held_prune(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        z = self.zsets.get(keys[1], {})
        pruned = 0
        for idx, rk in enumerate(keys[2:]):
            item_k = str(args[idx + 1])
            if rk not in self.kv and item_k in z:
                del z[item_k]
                pruned += 1
        return [1, pruned]

    def _sim_reconcile_held_finish(self, keys: list[str], args: list[Any]) -> list[Any]:
        if self.kv.get(keys[0]) != str(args[0]):
            return [0, b"LOST_LOCK"]
        fin = max(0, int(self.kv[keys[2]]) + int(self.kv.get(keys[3], "0")))
        self.kv[keys[5]] = str(fin)
        self.kv[keys[6]] = str(int(self.kv.get(keys[6], "0")) + 1)
        for dk in (keys[0], keys[1], keys[2], keys[3], keys[7]):
            self.kv.pop(dk, None)
        self.sets.pop(keys[4], None)
        return [1, fin]

    def _sim_reconcile_held_abort(self, keys: list[str], args: list[Any]) -> int:
        if self.kv.get(keys[0]) == str(args[0]):
            for dk in keys[:4]:
                self.kv.pop(dk, None)
            self.sets.pop(keys[4], None)
            return 1
        return 0

    def _sim_reconcile_db_hop(self, keys: list[str], args: list[Any]) -> list[Any]:
        item_k, hop_s, pg_cost, day = str(args[0]), str(args[1]), int(args[2]), str(args[3])
        rebuilding = (
            keys[8] in self.kv
            or len(self.hashes.get(keys[9], {})) > 0
            or len(self.hashes.get(keys[10], {})) > 0
            or (keys[0] not in self.kv and (keys[1] in self.hashes or keys[2] in self.hashes))
        )
        if rebuilding:
            return [0, b"REBUILD_ACTIVE", 0]
        h_log = self.hashes.setdefault(keys[1], {})
        added, disc = 0, 0
        if item_k not in h_log:
            h_log[item_k] = str(pg_cost)
            self.kv[keys[0]] = str(int(self.kv.get(keys[0], "0")) + pg_cost)
            added = pg_cost
        elif int(h_log[item_k]) != pg_cost:
            disc = 1
        if keys[6] not in self.kv and hop_s not in self.hashes.get(keys[5], {}):
            self.hashes.setdefault(keys[5], {})[hop_s] = str(pg_cost)
            self.kv[keys[3]] = str(int(self.kv.get(keys[3], "0")) + pg_cost)
        if keys[7] not in self.kv:
            self.kv[keys[7]] = f"settled:{pg_cost}:{day}"
        return [1, added, disc]

    def _sim_reconcile_db_agg(self, keys: list[str], args: list[Any]) -> list[Any]:
        enc_req, pg_cost, req_day = str(args[0]), int(args[1]), str(args[2])
        if (
            keys[9] in self.kv
            or keys[12] in self.kv
            or len(self.hashes.get(keys[10], {})) > 0
            or len(self.hashes.get(keys[11], {})) > 0
            or len(self.hashes.get(keys[13], {})) > 0
            or len(self.hashes.get(keys[14], {})) > 0
            or (keys[4] not in self.kv and (keys[8] in self.hashes or keys[5] in self.hashes))
            or (keys[6] not in self.kv and (keys[15] in self.hashes or keys[7] in self.hashes))
        ):
            return [0, b"REBUILD_ACTIVE"]
        if int(self.kv.get(keys[1], "0")) > 0:
            return [0, b"ACTIVE_HOLDS_PRESENT"]
        known_hops = sum(int(v) for v in self.hashes.get(keys[2], {}).values())
        needed_agg = max(0, pg_cost - known_hops)
        agg_raw = self.kv.get(keys[3])
        prev_agg, agg_day = (0, req_day) if agg_raw is None else (
            int(agg_raw.split(":")[0]), agg_raw.split(":")[1]
        )
        delta = needed_agg - prev_agg
        if delta == 0:
            return [1, 0]
        self.kv[keys[0]] = str(max(0, int(self.kv.get(keys[0], "0")) + delta))
        if needed_agg == 0:
            self.kv.pop(keys[3], None)
        else:
            self.kv[keys[3]] = f"{needed_agg}:{agg_day}"
        log_k = keys[5] if agg_day == req_day else keys[7]
        sp_k = keys[4] if agg_day == req_day else keys[6]
        h = self.hashes.setdefault(log_k, {})
        if needed_agg == 0:
            h.pop(enc_req, None)
        else:
            h[enc_req] = str(needed_agg)
        self.kv[sp_k] = str(max(0, int(self.kv.get(sp_k, "0")) + delta))
        return [1, delta]

    def _sim_rl_consume(self, keys: list[str], args: list[Any]) -> list[Any]:
        now, rpm, tpm, need_tok = float(args[0]), float(args[1]), float(args[2]), float(args[3])
        h_req = self.hashes.setdefault(keys[0], {})
        h_tok = self.hashes.setdefault(keys[1], {})
        req_t = float(h_req.get("tokens", rpm))
        req_ts = float(h_req.get("ts", now))
        tok_t = float(h_tok.get("tokens", tpm))
        tok_ts = float(h_tok.get("ts", now))
        new_req = min(rpm, req_t + max(0.0, now - req_ts) * (rpm / 60.0))
        new_tok = min(tpm, tok_t + max(0.0, now - tok_ts) * (tpm / 60.0))
        next_req_ts = max(req_ts, now)
        next_tok_ts = max(tok_ts, now)
        if new_req < 1.0:
            h_req["tokens"], h_req["ts"] = str(new_req), str(next_req_ts)
            h_tok["tokens"], h_tok["ts"] = str(new_tok), str(next_tok_ts)
            retry = max(1, math.ceil((1.0 - new_req) / (rpm / 60.0)))
            return [0, retry, math.floor(new_req), math.floor(new_tok), b"RPM_EXCEEDED"]
        if need_tok > tpm or new_tok < need_tok:
            h_req["tokens"], h_req["ts"] = str(new_req), str(next_req_ts)
            h_tok["tokens"], h_tok["ts"] = str(new_tok), str(next_tok_ts)
            retry = 60 if need_tok > tpm else max(1, math.ceil((need_tok - new_tok) / (tpm / 60.0)))
            return [0, retry, math.floor(new_req), math.floor(new_tok), b"TPM_EXCEEDED"]
        h_req["tokens"], h_req["ts"] = str(new_req - 1.0), str(next_req_ts)
        h_tok["tokens"], h_tok["ts"] = str(new_tok - need_tok), str(next_tok_ts)
        return [1, 0, math.floor(new_req - 1.0), math.floor(new_tok - need_tok), b"OK"]

    def _sim_conc_acquire(self, keys: list[str], args: list[Any]) -> list[Any]:
        lease_id, now, exp_ts, max_conc = (
            str(args[0]), float(args[1]), float(args[2]), int(args[3])
        )
        z = self.zsets.setdefault(keys[0], {})
        for k in [m for m, s in z.items() if s <= now]:
            del z[k]
        if lease_id not in z and len(z) >= max_conc:
            return [0, 1, len(z), b"CONCURRENCY_EXCEEDED"]
        z[lease_id] = exp_ts
        return [1, 0, len(z), b"OK"]

    def _sim_conc_renew(self, keys: list[str], args: list[Any]) -> list[Any]:
        lease_id, now, exp_ts = str(args[0]), float(args[1]), float(args[2])
        z = self.zsets.setdefault(keys[0], {})
        for k in [m for m, s in z.items() if s <= now]:
            del z[k]
        if lease_id not in z:
            return [0, b"LEASE_EXPIRED"]
        z[lease_id] = exp_ts
        return [1, b"RENEWED"]

    def _sim_velocity(self, keys: list[str], args: list[Any]) -> list[Any]:
        val, alpha, min_s, z_t, min_std = (
            float(args[0]), float(args[1]), int(args[2]), float(args[3]), float(args[4])
        )
        h = self.hashes.setdefault(keys[0], {})
        if "n" not in h:
            h["n"], h["mean"], h["var"] = "1", str(val), "0"
            return [0, b"0", b"COLD_START"]
        n, mean, var = float(h["n"]), float(h["mean"]), float(h["var"])
        if not (
            math.isfinite(n)
            and math.isfinite(mean)
            and math.isfinite(var)
            and n >= 0.0
            and n.is_integer()
            and var >= 0.0
        ):
            return [0, b"0", b"CORRUPTED_STATE"]
        prev_std = max(math.sqrt(max(var, 0.0)), min_std)
        z = (val - mean) / prev_std
        anomaly = 1 if (n >= min_s and z > z_t) else 0
        delta = val - mean
        h["n"] = str(n + 1)
        h["mean"] = str(mean + alpha * delta)
        h["var"] = str((1.0 - alpha) * (var + alpha * delta * delta))
        return [anomaly, f"{z:.6f}".encode(), b"OK"]


@pytest.mark.asyncio
async def test_fail_closed_paid_vs_zero_cost_when_redis_unavailable() -> None:
    guard_none = RedisBudgetGuard(redis_client=None)
    assert await guard_none.reserve("t1", "req_1", 1, 0.0) is True
    assert await guard_none.reserve("t1", "req_1", 1, 0.01) is False

    # Timeout & connection error both allow 0.0 and fail closed for > 0.0
    r_err = _InMemoryRedisDouble()
    r_err.raise_on_call = RedisConnectionError("down")
    guard_err = RedisBudgetGuard(redis_client=r_err)
    assert await guard_err.reserve("t1", "req_1", 1, 0.0) is True
    assert await guard_err.reserve("t1", "req_1", 1, 0.01) is False

    # Pre-registration failure aborts paid reserve without creating hold
    r_zadd = _InMemoryRedisDouble()
    r_zadd.fail_zadd_tenants = True
    guard_zadd = RedisBudgetGuard(redis_client=r_zadd)
    assert await guard_zadd.reserve("t1", "req_1", 1, 0.01) is False
    assert r_zadd.kv == {}

    # Timeout (I9)
    r_slow = _InMemoryRedisDouble()
    r_slow.delay_s = 0.2
    guard_slow = RedisBudgetGuard(redis_client=r_slow, redis_timeout_s=0.02)
    assert await guard_slow.reserve("t1", "req_1", 1, 0.0) is True
    assert await guard_slow.reserve("t1", "req_1", 1, 0.01) is False

    # Invalid inputs rejected
    assert await guard_err.reserve("t1", "req_1", 1, -0.01) is False
    assert await guard_err.reserve("t1", "req_1", 1, float("nan")) is False
    assert await guard_err.reserve("t1", "req_1", 0, 0.01) is False


@pytest.mark.asyncio
async def test_atomic_budget_caps_idempotency_overrun_and_tenant_isolation() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    limits = BudgetLimits(daily_budget_usd=0.06, per_request_cap_usd=0.05)

    # Client-supplied X-Request-Id with special chars (:, {, }) stays isolated per tenant
    weird_req = "req:foo:{bar}/1"
    ts0 = 1_765_900_000
    assert await guard.reserve("t1", weird_req, 1, 0.03, limits=limits, now_ts=ts0) is True
    assert await guard.reserve("t1", weird_req, 1, 0.03, limits=limits, now_ts=ts0) is True
    # Tenant t2 with the exact same X-Request-Id is completely independent
    assert await guard.reserve("t2", weird_req, 1, 0.04, limits=limits, now_ts=ts0) is True

    # Overrun: actual_usd (0.045) > reserved (0.03) -> updates true spend & blocks next hop
    overruns_before = BUDGET_OVERRUNS._value.get()
    out = await guard.settle("t1", weird_req, 1, 0.045, limits=limits, now_ts=ts0 + 5)
    assert out.ok is True
    assert out.status == "SETTLED"
    assert out.overrun_usd == pytest.approx(0.015)
    assert BUDGET_OVERRUNS._value.get() == overruns_before + 1
    assert BUDGET_BURN_RATIO._labelnames == ()  # No tenant/request labels

    # Hop 2 requesting 0.016 exceeds per_request_cap (0.045 + 0.016 > 0.05) -> denied
    assert await guard.reserve("t1", weird_req, 2, 0.016, limits=limits, now_ts=ts0 + 6) is False
    # Post-settle replay of hop 1 is denied
    assert await guard.reserve("t1", weird_req, 1, 0.01, limits=limits, now_ts=ts0 + 6) is False

    # Concurrent burst cannot overspend daily budget
    r2 = _InMemoryRedisDouble()
    g2 = RedisBudgetGuard(redis_client=r2)
    tight = BudgetLimits(daily_budget_usd=0.05, per_request_cap_usd=0.05)
    results = await asyncio.gather(
        *[
            g2.reserve("t1", f"burst_{i}", 1, 0.02, limits=tight, now_ts=ts0)
            for i in range(5)
        ]
    )
    assert sum(1 for x in results if x) == 2


@pytest.mark.asyncio
async def test_reaper_late_settlement_long_hold_and_tenant_cleanup_cas() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r, reservation_ttl_s=300)
    limits = BudgetLimits(daily_budget_usd=0.10, per_request_cap_usd=0.05)
    t0 = 1_765_900_000.0
    keys = _ScopeKeys.for_tenant("t1")
    enc_req = encode_key_component("req_long")

    assert await guard.reserve("t1", "req_long", 1, 0.04, limits=limits, now_ts=t0) is True
    # req_total persists (-1 TTL) while hold is active even > 24h later
    assert await r.ttl(keys.req_total(enc_req)) == -1
    assert (
        await guard.reserve("t1", "req_long", 2, 0.02, limits=limits, now_ts=t0 + 90_000)
        is False
    )

    # Reap after > 300s (and > 24h) -> REAPED releases held & req_total, keeps 7d TTL on req_total
    reaped = await guard.reap_expired(now_ts=t0 + 90_000)
    assert reaped == 1
    assert int(r.kv[keys.held]) == 0
    assert int(r.kv[keys.req_total(enc_req)]) == 0
    assert await r.ttl(keys.req_total(enc_req)) == 604800

    # New reserve on already-reaped hop 1 is denied
    assert (
        await guard.reserve("t1", "req_long", 1, 0.01, limits=limits, now_ts=t0 + 90_001)
        is False
    )

    # Late settlement after reaping (REAPED -> SETTLED) restores actual (0.035) to req_total & spend
    late = await guard.settle("t1", "req_long", 1, 0.035, limits=limits, now_ts=t0 + 90_005)
    assert late.status == "LATE_SETTLED"
    assert int(r.kv[keys.req_total(enc_req)]) == 35_000
    assert int(r.kv[keys.held]) == 0

    # Subsequent hop 2 respects restored req_total (0.035 + 0.02 > 0.05 -> denied)
    assert (
        await guard.reserve("t1", "req_long", 2, 0.02, limits=limits, now_ts=t0 + 90_006)
        is False
    )
    assert (
        await guard.reserve("t1", "req_long", 2, 0.015, limits=limits, now_ts=t0 + 90_006)
        is True
    )

    # Duplicate/concurrent late settlements do not double-count
    d1, d2 = await asyncio.gather(
        guard.settle("t1", "req_long", 1, 0.035, limits=limits, now_ts=t0 + 90_010),
        guard.settle("t1", "req_long", 1, 0.035, limits=limits, now_ts=t0 + 90_010),
    )
    assert d1.status == "ALREADY_SETTLED"
    assert d2.status == "ALREADY_SETTLED"

    from routellm.security.budget import _LUA_TENANT_INDEX_CLEANUP

    # Score-CAS tenant cleanup cannot remove tenant if concurrent reserve bumped score
    r.zsets["res_exp:tenants_z"]["t_race"] = t0 - 10
    await guard._run_lua(
        "tenant_index_cleanup",
        _LUA_TENANT_INDEX_CLEANUP,
        ["res_exp:tenants_z"],
        ["t_race", t0 - 50],
    )
    assert "t_race" in r.zsets["res_exp:tenants_z"]


@pytest.mark.asyncio
async def test_fallback_settlement_after_tombstone_expiry() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    miss_before = MISSING_RES_SETTLEMENTS._value.get()
    out = await guard.settle("t1", "req_miss", 1, 0.012, now_ts=1_765_900_000)
    assert out.status == "FALLBACK_SETTLED"
    assert MISSING_RES_SETTLEMENTS._value.get() == miss_before + 1
    out2 = await guard.settle("t1", "req_miss", 1, 0.012, now_ts=1_765_900_005)
    assert out2.status == "ALREADY_SETTLED"


@pytest.mark.asyncio
async def test_spend_rebuild_cas_stale_batch_large_drain_and_aggregate_target_zero() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    day = format_utc_day(datetime.fromtimestamp(1_765_900_000, tz=UTC))
    keys = _ScopeKeys.for_tenant("t1")

    # 1. Seed settled_log + settled_agg_log WITHOUT spend key
    r.hashes[keys.settled_log(day)] = {f"pre_{i}:1": "1000" for i in range(1, 1101)}  # 1,100 items
    r.hashes[keys.settled_agg_log(day)] = {"req_agg": "30000"}
    r.kv[keys.req_agg_applied("req_agg")] = f"30000:{day}"
    r.kv[keys.req_total("req_agg")] = "30000"
    r.sparse_empty_pages = 2  # Force empty batches with nonzero cursors during HSCAN

    # Paid reserve fails closed while spend missing with log present
    assert await guard.reserve("t1", "blk", 1, 0.01, now_ts=1_765_900_000) is False

    # Test A & B: CAS STALE_BATCH protection on both buffers + concurrent init lock contention
    r.kv[keys.spend_rebuild_lock(day)] = "other_tok:1"
    with pytest.raises(RebuildAbortedError, match="LOCKED"):
        await guard.rebuild_spend_from_log("t1", day)
    del r.kv[keys.spend_rebuild_lock(day)]

    from routellm.security.budget import (
        _LUA_REBUILD_FINALIZE,
        _LUA_REBUILD_INIT,
        _LUA_REBUILD_MARK_SCANS_DONE,
        _LUA_REBUILD_MERGE_AGG_BATCH,
        _LUA_REBUILD_MERGE_BATCH,
        _LUA_REBUILD_SCAN_BATCH,
    )

    # Start rebuild manually up to scans_done, then simulate concurrent settle -> STALE_BATCH
    tg_res = await guard._run_lua(
        "rebuild_init",
        _LUA_REBUILD_INIT,
        [
            keys.spend(day),
            keys.settled_log(day),
            keys.settled_agg_log(day),
            keys.spend_rebuild_lock(day),
            keys.spend_rebuild_gen(day),
            keys.spend_shadow(day),
            keys.spend_scans_done(day),
            keys.spend_live_buf(day),
            keys.spend_agg_live_buf(day),
        ],
        ["tok1"],
    )
    tg = tg_res[2].decode()
    await guard._run_lua(
        "rebuild_scan_batch",
        _LUA_REBUILD_SCAN_BATCH,
        [keys.spend_rebuild_lock(day), keys.spend_shadow(day)],
        [tg, str(1_100_000 + 30_000)],
    )
    await guard._run_lua(
        "rebuild_mark_scans_done",
        _LUA_REBUILD_MARK_SCANS_DONE,
        [keys.spend_rebuild_lock(day), keys.spend_scans_done(day), keys.spend_shadow(day)],
        [tg],
    )

    # Settle hop 1 (10_000) -> agg buffer "20000", hop 2 (15_000) -> agg buffer "5000"
    await guard.settle("t1", "req_agg", 1, 0.010, now_ts=1_765_900_001)
    await guard.settle("t1", "req_agg", 2, 0.015, now_ts=1_765_900_002)

    # Stale agg merge ("20000" when Redis holds "5000") -> STALE_BATCH, no deletion

    hop_merge_keys = [
        keys.spend_rebuild_lock(day),
        keys.spend_shadow(day),
        keys.settled_log(day),
        keys.spend_live_buf(day),
        keys.spend_scans_done(day),
    ]
    agg_merge_keys = [
        keys.spend_rebuild_lock(day),
        keys.spend_shadow(day),
        keys.settled_agg_log(day),
        keys.spend_agg_live_buf(day),
        keys.spend_scans_done(day),
    ]

    stale_agg = await guard._run_lua(
        "rebuild_merge_agg_batch",
        _LUA_REBUILD_MERGE_AGG_BATCH,
        agg_merge_keys,
        [tg, "req_agg", "20000"],
    )
    assert stale_agg[1] == b"STALE_BATCH"
    assert r.hashes[keys.spend_agg_live_buf(day)]["req_agg"] == "5000"

    # Whole-batch atomicity (Test C): 2nd item stale leaves 1st item untouched
    stale_hop = await guard._run_lua(
        "rebuild_merge_batch",
        _LUA_REBUILD_MERGE_BATCH,
        hop_merge_keys,
        [tg, "req_agg:1", "10000", "req_agg:2", "9999"],
    )
    assert stale_hop[1] == b"STALE_BATCH"
    assert r.hashes[keys.spend_live_buf(day)]["req_agg:1"] == "10000"

    # Settle hop 3 -> target agg becomes 0; drain & finalize deletes settled_agg_log["req_agg"]
    await guard.settle("t1", "req_agg", 3, 0.005, now_ts=1_765_900_003)
    await guard._drain_live_buffer(
        buf_key=keys.spend_live_buf(day),
        merge_name="rebuild_merge_batch",
        merge_src=_LUA_REBUILD_MERGE_BATCH,
        merge_keys=hop_merge_keys,
        token_gen=tg,
        batch_size=250,
        max_passes=10,
        max_batch_stale_retries=5,
        max_duration_s=5.0,
    )
    await guard._drain_live_buffer(
        buf_key=keys.spend_agg_live_buf(day),
        merge_name="rebuild_merge_agg_batch",
        merge_src=_LUA_REBUILD_MERGE_AGG_BATCH,
        merge_keys=agg_merge_keys,
        token_gen=tg,
        batch_size=250,
        max_passes=10,
        max_batch_stale_retries=5,
        max_duration_s=5.0,
    )
    fin = await guard._run_lua(
        "rebuild_finalize",
        _LUA_REBUILD_FINALIZE,
        [
            keys.spend_rebuild_lock(day),
            keys.spend_shadow(day),
            keys.spend(day),
            keys.settled_log(day),
            keys.settled_agg_log(day),
            keys.spend_live_buf(day),
            keys.spend_agg_live_buf(day),
            keys.spend_scans_done(day),
        ],
        [tg],
    )
    assert fin[0] == 1
    assert "req_agg" not in r.hashes[keys.settled_agg_log(day)]
    assert int(r.kv[keys.spend(day)]) == 1_100_000 + 30_000

    # Exceeding max_batch_stale_retries fails closed with RebuildContentionError
    r.hashes[keys.spend_live_buf(day)] = {"hot:1": "100"}
    r.kv[keys.spend_rebuild_lock(day)] = tg
    r.kv[keys.spend_scans_done(day)] = tg
    r.kv[keys.spend_shadow(day)] = "0"

    async def _mutate_hot() -> None:
        r.hashes[keys.spend_live_buf(day)]["hot:1"] = str(
            int(r.hashes[keys.spend_live_buf(day)]["hot:1"]) + 1
        )

    r.on_before_merge_hook = _mutate_hot
    with pytest.raises(RebuildContentionError):
        await guard._drain_live_buffer(
            buf_key=keys.spend_live_buf(day),
            merge_name="rebuild_merge_batch",
            merge_src=_LUA_REBUILD_MERGE_BATCH,
            merge_keys=hop_merge_keys,
            token_gen=tg,
            batch_size=10,
            max_passes=5,
            max_batch_stale_retries=2,
            max_duration_s=5.0,
        )


@pytest.mark.asyncio
async def test_reconcile_held_repairs_orig_exp_and_aborts_fail_closed_on_migration() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r, reservation_ttl_s=300)
    keys = _ScopeKeys.for_tenant("t1")
    t0 = 1_765_900_000
    day = format_utc_day(datetime.fromtimestamp(t0, tz=UTC))

    # Seed 250 reservations, 1 missing res_exp entry with already-expired orig_exp_ts, plus 1 orphan
    for i in range(250):
        r.kv[keys.res(f"r_{i}", 1)] = f"1000:{day}:1:{t0 + 300}"
        r.zsets.setdefault(keys.res_exp, {})[f"r_{i}:1"] = float(t0 + 300)
    r.kv[keys.res("missing_exp", 1)] = f"2000:{day}:1:{t0 - 60}"
    r.zsets[keys.res_exp]["orphan:1"] = float(t0 + 100)
    r.kv[keys.held] = "999999"  # Inflated held

    # Concurrent reservation added during SCAN
    ran_hook = False

    async def _concurrent_res() -> None:
        nonlocal ran_hook
        if not ran_hook:
            ran_hook = True
            await guard.reserve("t1", "conc_r", 1, 0.005, now_ts=t0)

    r.on_before_reconcile_scan_hook = _concurrent_res
    reconciled = await guard.reconcile_held("t1", batch_size=100)
    assert reconciled == 250 * 1000 + 2000 + 5000
    # Repaired missing_exp kept original expired timestamp (t0 - 60), NOT t0 + 300
    assert r.zsets[keys.res_exp]["missing_exp:1"] == float(t0 - 60)
    assert "orphan:1" not in r.zsets[keys.res_exp]

    # Cluster slot migration abort sets persistent held_suspect (no TTL) blocking paid calls
    r.cluster_node = "node_a"
    r.cluster_nodes_info = {"node_a": {"slots": ["[100->-node_b]"]}}
    aborts_before = HELD_RECONCILE_ABORTED.labels(reason="slot_migrating")._value.get()
    assert await guard.reconcile_held("t1", fail_closed_on_abort=True) is None
    assert HELD_RECONCILE_ABORTED.labels(reason="slot_migrating")._value.get() == aborts_before + 1
    assert await r.ttl(keys.held_suspect) == -1
    assert await guard.reserve("t1", "blocked_by_suspect", 1, 0.01, now_ts=t0) is False

    # MovedError during scan also aborts cleanly
    r.cluster_nodes_info = {"node_a": {"slots": [[0, 16383]]}}

    async def _moved() -> None:
        raise MovedError("100 127.0.0.1:7001")

    r.on_before_reconcile_scan_hook = _moved
    assert await guard.reconcile_held("t1", fail_closed_on_abort=True) is None
    assert await guard.reserve("t1", "still_blocked", 1, 0.01, now_ts=t0) is False

    # Clean reconcile clears persistent held_suspect
    r.on_before_reconcile_scan_hook = None
    assert await guard.reconcile_held("t1") is not None
    assert keys.held_suspect not in r.kv
    assert await guard.reserve("t1", "unblocked", 1, 0.01, now_ts=t0) is True


@pytest.mark.asyncio
async def test_postgres_recovery_downward_aggregate_and_judge_crash_repair() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    now_dt = datetime(2026, 12, 17, 1, 0, 0, tzinfo=UTC)
    day = format_utc_day(now_dt)
    keys = _ScopeKeys.for_tenant("t1")

    # 1. Recover hop_1 (0.010) + RequestRecord aggregate (0.030) -> agg remainder = 0.020
    sess1 = _FakeAsyncSession(
        hop_rows=[("t1", "req_pg", 1, 0.010, now_dt)],
        req_rows=[("req_pg", "t1", 0.030, now_dt)],
    )
    res1 = await guard.reconcile_from_db(sess1, now_dt=now_dt)  # type: ignore[arg-type]
    assert res1["added_micro"] == 30_000
    assert int(r.kv[keys.spend(day)]) == 30_000
    assert int(r.kv[keys.req_total("req_pg")]) == 30_000
    assert r.kv[keys.req_agg_applied("req_pg")] == f"20000:{day}"

    # 2. Downward PostgreSQL aggregate correction (0.030 -> 0.010) shrinks spend & req_total cleanly
    sess2 = _FakeAsyncSession(
        hop_rows=[("t1", "req_pg", 1, 0.010, now_dt)],
        req_rows=[("req_pg", "t1", 0.010, now_dt)],
    )
    await guard.reconcile_from_db(sess2, now_dt=now_dt)  # type: ignore[arg-type]
    assert int(r.kv[keys.spend(day)]) == 10_000
    assert int(r.kv[keys.req_total("req_pg")]) == 10_000
    assert keys.req_agg_applied("req_pg") not in r.kv

    # 3. Late settle for already-reconciled hop with different cost (0.015) converges both ledgers
    disc_before = BUDGET_DISCREPANCIES.labels(source="settle_vs_reconcile")._value.get()
    out = await guard.settle("t1", "req_pg", 1, 0.015, now_ts=now_dt.timestamp())
    assert out.status == "CONFLICT_CORRECTED"
    assert int(r.kv[keys.spend(day)]) == 15_000
    assert int(r.kv[keys.req_total("req_pg")]) == 15_000
    assert BUDGET_DISCREPANCIES.labels(source="settle_vs_reconcile")._value.get() == disc_before + 1

    # 4. Judge isolation (client named "__judge__" cannot collide with {j:judge_overhead})
    assert await guard.reserve("__judge__", "j_client", 1, 0.01, now_ts=now_dt.timestamp()) is True
    assert await guard.reserve_judge("j_sys", 1, 0.01, now_ts=now_dt.timestamp()) is True
    jkeys = _ScopeKeys.for_judge()
    # Simulate judge crash repair: delete routed_spend_log entry, replay ALREADY_SETTLED settle()
    r.hashes.pop(jkeys.routed_spend_log(day), None)
    r.kv.pop(jkeys.routed_spend_total(day), None)
    replay = await guard.settle("t1", "req_pg", 1, 0.015, now_ts=now_dt.timestamp())
    assert replay.status == "ALREADY_SETTLED"
    assert int(r.kv[jkeys.routed_spend_total(day)]) == 15_000


@pytest.mark.asyncio
async def test_corrupted_redis_state_fails_closed_without_mutation() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    keys = _ScopeKeys.for_tenant("t1")
    r.kv[keys.held] = "not_an_int"
    assert await guard.reserve("t1", "req_bad", 1, 0.01, now_ts=1_765_900_000) is False
    assert r.kv[keys.held] == "not_an_int"


@pytest.mark.asyncio
async def test_rate_limiter_atomic_buckets_refill_concurrency_and_velocity() -> None:
    r = _InMemoryRedisDouble()
    limiter = RedisRateLimiter(redis_client=r, concurrency_lease_s=60)
    t0 = 1_765_900_000.0

    # TPM rejection must NOT consume RPM token, and must persist refilled state
    ok1 = await limiter.check_and_consume(
        "k1", est_tokens=60, rpm_limit=2, tpm_limit=100, now_ts=t0
    )
    assert ok1.allowed is True
    rej = await limiter.check_and_consume(
        "k1", est_tokens=80, rpm_limit=2, tpm_limit=100, now_ts=t0 + 1
    )
    assert rej.allowed is False
    assert rej.reason == "TPM_EXCEEDED"
    assert rej.retry_after_s >= 1
    assert float(r.hashes["rl:{k:k1}:req"]["ts"]) == t0 + 1

    # Next small-token request uses the unconsumed RPM token
    ok2 = await limiter.check_and_consume(
        "k1", est_tokens=10, rpm_limit=2, tpm_limit=100, now_ts=t0 + 1
    )
    assert ok2.allowed is True

    # Concurrency lease ownership: duplicate X-Request-Id holds distinct lease_ids
    c1 = await limiter.acquire_concurrency("k1", "dup_req", max_concurrency=2, now_ts=t0)
    c2 = await limiter.acquire_concurrency("k1", "dup_req", max_concurrency=2, now_ts=t0)
    c3 = await limiter.acquire_concurrency("k1", "dup_req", max_concurrency=2, now_ts=t0)
    assert c1.allowed and c2.allowed and not c3.allowed
    assert c1.lease_id != c2.lease_id
    await limiter.release_concurrency("k1", c1.lease_id)
    assert await limiter.renew_concurrency("k1", c2.lease_id or "", now_ts=t0 + 30) is True
    # After lease expiry, renew returns False rather than resurrecting slot
    assert await limiter.renew_concurrency("k1", c2.lease_id or "", now_ts=t0 + 120) is False

    # Context manager releases on exception
    with pytest.raises(RuntimeError):
        async with limiter.concurrency_slot(
            "k1", "ctx_req", max_concurrency=1, now_ts=t0 + 200
        ) as c4:
            assert c4.allowed is True
            raise RuntimeError("boom")
    c5 = await limiter.acquire_concurrency("k1", "ctx_req2", max_concurrency=1, now_ts=t0 + 201)
    assert c5.allowed is True

    # Fail closed on Redis unavailable / error
    down = RedisRateLimiter(redis_client=None)
    rl_down = await down.check_and_consume("k1", est_tokens=1, rpm_limit=10, tpm_limit=100)
    assert rl_down.reason == "REDIS_UNAVAILABLE"
    conc_down = await down.acquire_concurrency("k1", "r", max_concurrency=1)
    assert conc_down.reason == "REDIS_UNAVAILABLE"

    # Cross-worker RedisSpendVelocityStore
    vel = RedisSpendVelocityStore(redis_client=r, min_samples=3, z_threshold=3.0)
    for _ in range(3):
        f, _ = await vel.record_and_check("k1", 0.001)
        assert f is False
    spike, z = await vel.record_and_check("k1", 0.05)
    assert spike is True and z > 3.0


@pytest.mark.asyncio
async def test_cross_midnight_settle_with_either_day_rebuilding() -> None:
    keys = _ScopeKeys.for_tenant("t1")
    ts_d1 = 1_765_929_590  # 2025-12-16 23:59:50 UTC
    ts_d2 = ts_d1 + 20     # 2025-12-17 00:00:10 UTC
    day1 = format_utc_day(datetime.fromtimestamp(ts_d1, tz=UTC))
    day2 = format_utc_day(datetime.fromtimestamp(ts_d2, tz=UTC))
    assert day1 != day2

    # Case A: res_day == day2 is rebuilding while agg_day == day1 is NOT rebuilding.
    # Must buffer hop on day2 and update agg_day (day1) directly without stranding day1 buffer.
    r_a = _InMemoryRedisDouble()
    g_a = RedisBudgetGuard(redis_client=r_a)
    r_a.kv[keys.res("req_a", 1)] = f"20000:{day2}:1:{ts_d2 + 300}"
    r_a.kv[keys.held] = "20000"
    r_a.kv[keys.req_active("req_a")] = "1"
    r_a.kv[keys.req_total("req_a")] = "50000"
    r_a.kv[keys.req_agg_applied("req_a")] = f"30000:{day1}"
    r_a.hashes[keys.settled_agg_log(day1)] = {"req_a": "30000"}
    r_a.kv[keys.spend(day1)] = "30000"
    r_a.kv[keys.spend_rebuild_lock(day2)] = "other:1"

    out_a = await g_a.settle("t1", "req_a", 1, 0.012, now_ts=ts_d2)
    assert out_a.ok is True
    assert r_a.hashes.get(keys.spend_agg_live_buf(day1), {}) == {}
    assert r_a.hashes[keys.spend_live_buf(day2)]["req_a:1"] == "12000"
    assert int(r_a.kv[keys.spend(day1)]) == 18_000
    assert r_a.hashes[keys.settled_agg_log(day1)]["req_a"] == "18000"

    # Case B: agg_day == day1 IS rebuilding while res_day == day2 is NOT rebuilding.
    # Must buffer new_agg into spend_agg_live_buf(day1) so day1 rebuild converges without loss.
    r_b = _InMemoryRedisDouble()
    g_b = RedisBudgetGuard(redis_client=r_b)
    r_b.kv[keys.res("req_b", 1)] = f"20000:{day2}:1:{ts_d2 + 300}"
    r_b.kv[keys.held] = "20000"
    r_b.kv[keys.req_active("req_b")] = "1"
    r_b.kv[keys.req_total("req_b")] = "50000"
    r_b.kv[keys.req_agg_applied("req_b")] = f"30000:{day1}"
    r_b.hashes[keys.settled_agg_log(day1)] = {"req_b": "30000"}
    # Simulate day1 rebuild in progress after scan step finished: shadow=30000, scans_done=tok:1
    r_b.kv[keys.spend_rebuild_lock(day1)] = "tok_b:1"
    r_b.kv[keys.spend_rebuild_gen(day1)] = "1"
    r_b.kv[keys.spend_shadow(day1)] = "30000"
    r_b.kv[keys.spend_scans_done(day1)] = "tok_b:1"

    out_b = await g_b.settle("t1", "req_b", 1, 0.010, now_ts=ts_d2)
    assert out_b.ok is True
    assert int(r_b.kv[keys.spend(day2)]) == 10_000
    assert r_b.hashes[keys.spend_agg_live_buf(day1)]["req_b"] == "20000"
    del r_b.kv[keys.spend_rebuild_lock(day1)]
    rebuilt_d1 = await g_b.rebuild_spend_from_log("t1", day1)
    assert rebuilt_d1 == 20_000
    assert int(r_b.kv[keys.spend(day1)]) == 20_000


@pytest.mark.asyncio
async def test_reconcile_db_agg_refuses_when_spend_agg_day_missing() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    dt_agg = datetime(2026, 12, 16, 23, 55, 0, tzinfo=UTC)
    dt_req = datetime(2026, 12, 17, 0, 5, 0, tzinfo=UTC)
    agg_day = format_utc_day(dt_agg)
    keys = _ScopeKeys.for_tenant("t1")

    # Request settled aggregate remainder on agg_day, spend(agg_day) evicted while log remains
    r.kv[keys.req_agg_applied("req_x")] = f"30000:{agg_day}"
    r.kv[keys.req_total("req_x")] = "30000"
    r.hashes[keys.settled_agg_log(agg_day)] = {"req_x": "30000", "other_req": "50000"}

    sess = _FakeAsyncSession(
        hop_rows=[],
        req_rows=[("req_x", "t1", 0.045, dt_req)],
    )
    res = await guard.reconcile_from_db(sess, now_dt=dt_req)  # type: ignore[arg-type]
    assert res["added_micro"] == 0
    assert keys.spend(agg_day) not in r.kv
    rebuilt = await guard.rebuild_spend_from_log("t1", agg_day)
    assert rebuilt == 80_000


@pytest.mark.asyncio
async def test_reconcile_held_init_redis_failure_aborts_fail_closed() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    keys = _ScopeKeys.for_tenant("t1")
    aborts_before = HELD_RECONCILE_ABORTED.labels(reason="slot_migration_or_error")._value.get()

    async def _fail_init() -> None:
        raise MovedError("100 127.0.0.1:7001")

    r.on_before_reconcile_init_hook = _fail_init
    assert await guard.reconcile_held("t1", fail_closed_on_abort=True) is None
    assert (
        HELD_RECONCILE_ABORTED.labels(reason="slot_migration_or_error")._value.get()
        == aborts_before + 1
    )
    assert await r.ttl(keys.held_suspect) == -1
    assert await guard.reserve("t1", "blocked", 1, 0.01, now_ts=1_765_900_000) is False

    # Recover cleanly once init succeeds
    r.on_before_reconcile_init_hook = None
    assert await guard.reconcile_held("t1") == 0
    assert await guard.reserve("t1", "allowed", 1, 0.01, now_ts=1_765_900_000) is True


@pytest.mark.asyncio
async def test_reap_expired_tenant_pagination_and_corrupted_held_isolation() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r, reservation_ttl_s=10)
    t0 = 1_765_900_000.0
    for i in range(5):
        assert await guard.reserve(f"tenant_{i}", "req_1", 1, 0.01, now_ts=t0) is True

    # Each pass processes max_tenants_per_pass=2; advancing cursor reaches all 5 tenants in 3 passes
    total_reaped = 0
    for _ in range(3):
        total_reaped += await guard.reap_expired(now_ts=t0 + 20, max_tenants_per_pass=2)
    assert total_reaped == 5

    # Corrupted held key on one tenant must NOT abort reaping for another tenant or __judge__
    r2 = _InMemoryRedisDouble()
    g2 = RedisBudgetGuard(redis_client=r2, reservation_ttl_s=10)
    assert await g2.reserve("t_bad", "r_b", 1, 0.01, now_ts=t0) is True
    assert await g2.reserve("t_good", "r_g", 1, 0.01, now_ts=t0) is True
    assert await g2.reserve_judge("r_j", 1, 0.01, now_ts=t0) is True
    r2.kv[_ScopeKeys.for_tenant("t_bad").held] = "not_an_int"

    corrupted_before = CORRUPTED_STATE_TOTAL.labels(operation="reap")._value.get()
    reaped2 = await g2.reap_expired(now_ts=t0 + 20, max_tenants_per_pass=10)
    assert reaped2 == 2  # t_good + __judge__ both reaped despite t_bad corruption
    assert CORRUPTED_STATE_TOTAL.labels(operation="reap")._value.get() >= corrupted_before + 1
    assert int(r2.kv[_ScopeKeys.for_tenant("t_good").held]) == 0
    assert int(r2.kv[_ScopeKeys.for_judge().held]) == 0


@pytest.mark.asyncio
async def test_settle_judge_validation_and_redis_outage() -> None:
    t0 = 1_765_900_000
    g_none = RedisBudgetGuard(redis_client=None)
    out_none = await g_none.settle_judge("req_j", 1, 0.01, now_ts=t0)
    assert out_none.ok is False and out_none.status == "REDIS_UNAVAILABLE"

    r_err = _InMemoryRedisDouble()
    r_err.raise_on_call = RedisConnectionError("redis down")
    g_err = RedisBudgetGuard(redis_client=r_err)
    out_err = await g_err.settle_judge("req_j", 1, 0.01, now_ts=t0)
    assert out_err.ok is False and out_err.status == "REDIS_UNAVAILABLE"

    r = _InMemoryRedisDouble()
    g = RedisBudgetGuard(redis_client=r)
    assert (await g.settle_judge("req_j", 0, 0.01, now_ts=t0)).status == "INVALID_INPUT"
    assert (await g.settle_judge("req_j", True, 0.01, now_ts=t0)).status == "INVALID_INPUT"
    assert (await g.settle_judge("", 1, 0.01, now_ts=t0)).status == "INVALID_INPUT"
    out_clamped = await g.settle_judge("req_j", 1, True, now_ts=t0)  # type: ignore[arg-type]
    assert out_clamped.ok is True and out_clamped.settled_actual_usd == 0.0
    out_nan = await g.settle_judge("req_j2", 1, float("nan"), now_ts=t0)
    assert out_nan.ok is True and out_nan.settled_actual_usd == 0.0


@pytest.mark.asyncio
async def test_adjacent_day_fallback_identical_and_conflicting_replays() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    t_d1 = 1_765_929_590  # day 1
    t_d2 = t_d1 + 60      # day 2 (adjacent)
    day1 = format_utc_day(datetime.fromtimestamp(t_d1, tz=UTC))
    day2 = format_utc_day(datetime.fromtimestamp(t_d2, tz=UTC))
    keys = _ScopeKeys.for_tenant("t1")

    assert await guard.reserve("t1", "req_adj", 1, 0.015, now_ts=t_d1) is True
    out1 = await guard.settle("t1", "req_adj", 1, 0.010, now_ts=t_d1)
    assert out1.ok is True and out1.day == day1

    # Simulate settled tombstone expiry while settled_log(day1) remains
    r.kv.pop(keys.settled(encode_key_component("req_adj"), 1), None)

    # Identical replay on day2 returns authoritative day1 and does not touch day2 spend
    same = await guard.settle("t1", "req_adj", 1, 0.010, now_ts=t_d2)
    assert same.ok is True and same.status == "ALREADY_SETTLED"
    assert same.day == day1
    assert keys.spend(day2) not in r.kv

    # Conflicting replay on day2 updates day1 in place without creating day2 spend
    r.kv.pop(keys.settled(encode_key_component("req_adj"), 1), None)
    diff = await guard.settle("t1", "req_adj", 1, 0.025, now_ts=t_d2)
    assert diff.ok is True and diff.status == "CONFLICT_CORRECTED"
    assert diff.day == day1
    assert int(r.kv[keys.spend(day1)]) == 25_000
    assert int(r.kv[keys.req_total("req_adj")]) == 25_000
    assert keys.spend(day2) not in r.kv
    assert keys.settled_log(day2) not in r.hashes


@pytest.mark.asyncio
async def test_rebuild_phase1_heartbeat_stale_lock_rejection_and_timeout() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    day = "20261217"
    keys = _ScopeKeys.for_tenant("t1")
    r.hashes[keys.settled_log(day)] = {"h_1:1": "5000", "h_2:1": "7000"}
    r.sparse_empty_pages = 3

    # Empty HSCAN pages emit _LUA_REBUILD_HEARTBEAT keeping lock valid and finish cleanly
    assert await guard.rebuild_spend_from_log("t1", day) == 12_000

    # Stale worker encountering a newer generation's lock during Phase 1 aborts without refreshing
    r2 = _InMemoryRedisDouble()
    g2 = RedisBudgetGuard(redis_client=r2)
    r2.hashes[keys.settled_log(day)] = {"h_1:1": "5000"}
    r2.sparse_empty_pages = 2
    r2.kv.pop(keys.spend(day), None)

    hijacked = False

    async def _hijack_on_second_hscan(hkey: str, cursor: int) -> None:
        nonlocal hijacked
        if hkey == keys.settled_log(day) and cursor > 0 and not hijacked:
            hijacked = True
            r2.kv[keys.spend_rebuild_lock(day)] = "newer_worker:99"
            r2.ttls[keys.spend_rebuild_lock(day)] = 17

    r2.on_after_hscan_hook = _hijack_on_second_hscan
    with pytest.raises(RebuildAbortedError, match="LOST_LOCK"):
        await g2.rebuild_spend_from_log("t1", day)
    # Newer generation's lock TTL must NOT have been refreshed to 30 by stale worker
    assert r2.ttls[keys.spend_rebuild_lock(day)] == 17

    # Bounded Phase 1 timeout raises RebuildDrainTimeoutError
    r3 = _InMemoryRedisDouble()
    g3 = RedisBudgetGuard(redis_client=r3)
    r3.hashes[keys.settled_log(day)] = {"h_1:1": "5000", "h_2:1": "6000"}
    r3.delay_s = 0.03
    r3.sparse_empty_pages = 3
    with pytest.raises(RebuildDrainTimeoutError):
        await g3.rebuild_spend_from_log("t1", day, batch_size=1, max_duration_s=0.01)


@pytest.mark.asyncio
async def test_ratelimit_validation_and_corrupted_nonfinite_ewma_state() -> None:
    r = _InMemoryRedisDouble()
    limiter = RedisRateLimiter(redis_client=r, concurrency_lease_s=60)
    with pytest.raises(ValueError, match="now_ts"):
        await limiter.renew_concurrency("k1", "lease_1", now_ts=float("nan"))
    with pytest.raises(ValueError, match="now_ts"):
        await limiter.renew_concurrency("k1", "lease_1", now_ts=-5.0)
    with pytest.raises(ValueError, match="now_ts"):
        await limiter.renew_concurrency("k1", "lease_1", now_ts=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="rpm_limit"):
        await limiter.check_and_consume("k1", est_tokens=1, rpm_limit=2_000_000_000, tpm_limit=100)
    with pytest.raises(ValueError, match="tpm_limit"):
        await limiter.check_and_consume("k1", est_tokens=1, rpm_limit=10, tpm_limit=2_000_000_000)

    # Corrupted non-finite persisted EWMA values fail safely without overwriting Redis state
    vel = RedisSpendVelocityStore(redis_client=r, min_samples=3, z_threshold=3.0)
    r.hashes["velocity:{k:k_bad}"] = {"n": "5", "mean": "inf", "var": "nan"}
    flagged, z = await vel.record_and_check("k_bad", 0.01)
    assert flagged is False and z == 0.0
    assert r.hashes["velocity:{k:k_bad}"] == {"n": "5", "mean": "inf", "var": "nan"}


@pytest.mark.asyncio
async def test_settle_toctou_concurrent_reconcile_agg_and_tombstone_retry() -> None:
    keys = _ScopeKeys.for_tenant("t1")
    dt_day1 = datetime(2026, 12, 16, 23, 50, 0, tzinfo=UTC)
    dt_day2 = datetime(2026, 12, 17, 0, 5, 0, tzinfo=UTC)
    day1 = format_utc_day(dt_day1)
    day2 = format_utc_day(dt_day2)
    assert day1 != day2

    # Case 1: Concurrent reconcile_from_db() inserts req_agg_applied for day1 between
    # _settle_scope()'s peek (day2) and _LUA_SETTLE.
    r1 = _InMemoryRedisDouble()
    g1 = RedisBudgetGuard(redis_client=r1)
    r1.kv[keys.spend(day1)] = "100000"
    sess = _FakeAsyncSession(hop_rows=[], req_rows=[("req_race", "t1", 0.030, dt_day1)])
    call_num = 0
    snap_kv: dict[str, str] = {}
    snap_hashes: dict[str, dict[str, str]] = {}

    async def _reconcile_before_first_settle(_k: list[str], _a: list[Any]) -> None:
        nonlocal call_num, snap_kv, snap_hashes
        call_num += 1
        if call_num == 1:
            await g1.reconcile_from_db(sess, now_dt=dt_day2)  # type: ignore[arg-type]
            snap_kv = dict(r1.kv)
            snap_hashes = {k: dict(v) for k, v in r1.hashes.items()}
        elif call_num == 2:
            assert r1.settle_call_statuses == ["RETRY_KEYS"]
            assert r1.kv == snap_kv
            assert r1.hashes == snap_hashes

    r1.on_before_settle_hook = _reconcile_before_first_settle
    out1 = await g1.settle("t1", "req_race", 1, 0.010, now_ts=dt_day2.timestamp())
    assert r1.settle_call_statuses == ["RETRY_KEYS", "FALLBACK_SETTLED"]
    assert out1.ok is True and out1.status == "FALLBACK_SETTLED"
    assert int(r1.kv[keys.req_total("req_race")]) == 30_000
    assert r1.kv[keys.req_agg_applied("req_race")] == f"20000:{day1}"
    assert r1.hashes[keys.settled_agg_log(day1)]["req_race"] == "20000"
    assert int(r1.kv[keys.spend(day1)]) == 120_000
    assert r1.hashes[keys.settled_log(day2)]["req_race:1"] == "10000"
    assert int(r1.kv[keys.spend(day2)]) == 10_000
    assert "req_race" not in r1.hashes.get(keys.settled_agg_log(day2), {})
    net_delta = (int(r1.kv[keys.spend(day1)]) - 100_000) + int(r1.kv[keys.spend(day2)])
    assert net_delta == 30_000

    # Case 2: Concurrent reconcile_from_db() inserts a >1d-old tombstone between peek & Lua
    dt_day0 = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    day0 = format_utc_day(dt_day0)
    r2 = _InMemoryRedisDouble()
    g2 = RedisBudgetGuard(redis_client=r2)
    sess2 = _FakeAsyncSession(
        hop_rows=[("t1", "req_tomb_race", 1, 0.015, dt_day0)],
        req_rows=[],
    )
    injected2 = False

    async def _tomb_before_first_settle(_k: list[str], _a: list[Any]) -> None:
        nonlocal injected2
        if not injected2:
            injected2 = True
            await g2.reconcile_from_db(sess2, now_dt=dt_day2)  # type: ignore[arg-type]

    r2.on_before_settle_hook = _tomb_before_first_settle
    out2 = await g2.settle("t1", "req_tomb_race", 1, 0.020, now_ts=dt_day2.timestamp())
    assert r2.settle_call_statuses == ["RETRY_KEYS", "CONFLICT_CORRECTED"]
    assert out2.ok is True and out2.day == day0
    assert int(r2.kv[keys.spend(day0)]) == 20_000
    assert keys.spend(day2) not in r2.kv


@pytest.mark.asyncio
async def test_settle_retry_exhaustion_fails_closed_without_mutation() -> None:
    r = _InMemoryRedisDouble()
    guard = RedisBudgetGuard(redis_client=r)
    keys = _ScopeKeys.for_tenant("t1")
    ts_cur = 1_765_950_000
    days = ["20261214", "20261215", "20261216"]
    attempt_idx = 0

    async def _flip_tomb_day(_k: list[str], _a: list[Any]) -> None:
        nonlocal attempt_idx
        d = days[attempt_idx % len(days)]
        attempt_idx += 1
        r.kv[keys.settled("req_churn", 1)] = f"settled:5000:{d}"

    r.on_before_settle_hook = _flip_tomb_day
    out = await guard.settle("t1", "req_churn", 1, 0.012, now_ts=ts_cur)
    assert out.ok is False and out.status == "RETRY_EXHAUSTED"
    assert r.settle_call_statuses == ["RETRY_KEYS", "RETRY_KEYS", "RETRY_KEYS"]
    assert keys.req_total("req_churn") not in r.kv
    assert keys.req_applied("req_churn") not in r.hashes
    for d in days + [format_utc_day(datetime.fromtimestamp(ts_cur, tz=UTC))]:
        assert keys.spend(d) not in r.kv
        assert keys.settled_log(d) not in r.hashes
