"""Atomic Redis Lua budget guard, reaper, spend rebuild, and DB reconciliation (M5.2)."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from prometheus_client import Counter, Gauge, Histogram
from redis.exceptions import (
    AskError,
    ClusterDownError,
    MovedError,
    RedisError,
    TryAgainError,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from routellm.db.models import ModelCallRecord, RequestRecord

logger = logging.getLogger(__name__)

MICRO_USD_PER_USD = 1_000_000
MAX_MICRO_USD = 1_000_000_000_000_000  # 10^15 micro-USD ($1B), exact in 53-bit Lua numbers
RETENTION_TTL_S = 604_800  # 7 days
TENANT_INDEX_TTL_S = 86_400  # 24 hours
LOCK_TTL_S = 30
SHADOW_TTL_S = 120
RECONCILE_SCRATCH_TTL_S = 300
DEFAULT_RESERVATION_TTL_S = 300
DEFAULT_RETENTION_DAYS = 7

BUDGET_BURN_RATIO = Gauge(
    "routellm_security_budget_burn_ratio",
    "Observed tenant daily budget burn ratio",
)
BUDGET_EVENTS = Counter(
    "routellm_security_budget_events_total",
    "Total budget guard events by outcome",
    ["outcome"],
)
BUDGET_OVERRUNS = Counter(
    "routellm_security_budget_overruns_total",
    "Total settlements where actual cost exceeded reserved cost",
)
BUDGET_DISCREPANCIES = Counter(
    "routellm_security_budget_discrepancies_total",
    "Total budget reconciliation cost discrepancies",
    ["source"],
)
HELD_RECONCILE_ABORTED = Counter(
    "routellm_security_held_reconcile_aborted_total",
    "Total aborted held reconciliation passes",
    ["reason"],
)
CORRUPTED_STATE_TOTAL = Counter(
    "routellm_security_corrupted_state_total",
    "Total corrupted Redis state detections",
    ["operation"],
)
MISSING_RES_SETTLEMENTS = Counter(
    "routellm_security_settlement_missing_reservation_total",
    "Total fallback settlements recorded without active reservation",
)
GUARD_LATENCY_MS = Histogram(
    "routellm_security_guard_latency_ms",
    "Security guard operation latency in milliseconds",
    ["stage"],
    buckets=[0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 25.0, 50.0, 100.0],
)

_TENANTS_ZSET_KEY = "res_exp:tenants_z"
_JUDGE_SLOT_TAG = "{j:judge_overhead}"


class BudgetRebuildError(RuntimeError):
    """Raised when spend rebuild or held reconciliation cannot safely complete."""


class RebuildContentionError(BudgetRebuildError):
    """Raised when STALE_BATCH retries are exhausted during live-buffer draining."""


class RebuildDrainTimeoutError(BudgetRebuildError):
    """Raised when live-buffer draining exceeds configured deadline or pass bounds."""


class RebuildNoProgressError(BudgetRebuildError):
    """Raised when a complete HSCAN pass drains zero items while buffer is non-empty."""


class RebuildAbortedError(BudgetRebuildError):
    """Raised when a rebuild Lua script aborts due to lock loss or state error."""


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    """Per-tenant budget limits in USD."""

    daily_budget_usd: float = 5.0
    per_request_cap_usd: float = 0.05
    judge_spend_cap_ratio: float = 0.10
    judge_bootstrap_floor_usd: float = 0.05
    judge_max_daily_cap_usd: float = 5.0


@dataclass(frozen=True, slots=True)
class SettlementOutcome:
    """Structured result returned by settle operations."""

    ok: bool
    status: str
    overrun_usd: float
    day: str
    settled_actual_usd: float


def encode_key_component(raw: str) -> str:
    """Percent-encode key components so ':', '{', '}', and whitespace cannot appear."""
    if not isinstance(raw, str) or not raw:
        raise ValueError("Key component must be a non-empty string")
    return urllib.parse.quote(raw, safe="-_.~")


def usd_to_micro(usd: float) -> int:
    """Convert finite non-negative float USD to integer micro-USD within Lua 53-bit bounds."""
    if isinstance(usd, bool) or not isinstance(usd, (int, float)):
        raise ValueError("usd must be numeric")
    val = float(usd)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError("usd must be finite and non-negative")
    micro = int(round(val * MICRO_USD_PER_USD))
    if micro < 0 or micro > MAX_MICRO_USD:
        raise ValueError("usd micro value out of bounds")
    return micro


def micro_to_usd(micro: int) -> float:
    return round(micro / float(MICRO_USD_PER_USD), 6)


def _clamp_actual_micro(actual_usd: Any) -> int:
    """Clamp non-finite/negative/non-numeric settlement costs safely to [0, MAX_MICRO_USD]."""
    if isinstance(actual_usd, bool) or not isinstance(actual_usd, (int, float)):
        return 0
    f_usd = float(actual_usd)
    if not math.isfinite(f_usd) or f_usd < 0.0:
        return 0
    return min(MAX_MICRO_USD, int(round(f_usd * MICRO_USD_PER_USD)))


def format_utc_day(dt: datetime | date | None = None) -> str:
    """Format canonical 8-digit UTC day string YYYYMMDD."""
    if dt is None:
        return datetime.now(UTC).strftime("%Y%m%d")
    if isinstance(dt, datetime):
        return dt.astimezone(UTC).strftime("%Y%m%d")
    return dt.strftime("%Y%m%d")


def _day_minus_one(day_str: str) -> str:
    parsed = datetime.strptime(day_str, "%Y%m%d").date()
    return (parsed - timedelta(days=1)).strftime("%Y%m%d")


@dataclass(frozen=True, slots=True)
class _ScopeKeys:
    """Hash-tagged Redis key builder guaranteeing single-slot Redis Cluster compatibility."""

    slot_tag: str

    @classmethod
    def for_tenant(cls, tenant_id: str) -> _ScopeKeys:
        return cls(slot_tag=f"{{t:{encode_key_component(tenant_id)}}}")

    @classmethod
    def for_judge(cls) -> _ScopeKeys:
        return cls(slot_tag=_JUDGE_SLOT_TAG)

    def spend(self, day: str) -> str:
        return f"spend:{self.slot_tag}:{day}"

    def settled_log(self, day: str) -> str:
        return f"settled_log:{self.slot_tag}:{day}"

    def settled_agg_log(self, day: str) -> str:
        return f"settled_agg_log:{self.slot_tag}:{day}"

    def spend_live_buf(self, day: str) -> str:
        return f"spend_live_buf:{self.slot_tag}:{day}"

    def spend_agg_live_buf(self, day: str) -> str:
        return f"spend_agg_live_buf:{self.slot_tag}:{day}"

    def spend_rebuild_lock(self, day: str) -> str:
        return f"spend_rebuild_lock:{self.slot_tag}:{day}"

    def spend_rebuild_gen(self, day: str) -> str:
        return f"spend_rebuild_gen:{self.slot_tag}:{day}"

    def spend_shadow(self, day: str) -> str:
        return f"spend_shadow:{self.slot_tag}:{day}"

    def spend_scans_done(self, day: str) -> str:
        return f"spend_rebuild_scans_done:{self.slot_tag}:{day}"

    @property
    def held(self) -> str:
        return f"held:{self.slot_tag}"

    @property
    def held_suspect(self) -> str:
        return f"held_suspect:{self.slot_tag}"

    @property
    def epoch(self) -> str:
        return f"epoch:{self.slot_tag}"

    @property
    def res_exp(self) -> str:
        return f"res_exp:{self.slot_tag}"

    @property
    def res_prefix(self) -> str:
        return f"res:{self.slot_tag}:"

    def res(self, enc_req: str, hop: int) -> str:
        return f"res:{self.slot_tag}:{enc_req}:{hop}"

    def res_from_item(self, item_key: str) -> str:
        return f"res:{self.slot_tag}:{item_key}"

    def settled(self, enc_req: str, hop: int) -> str:
        return f"settled:{self.slot_tag}:{enc_req}:{hop}"

    def settled_from_item(self, item_key: str) -> str:
        return f"settled:{self.slot_tag}:{item_key}"

    def req_total(self, enc_req: str) -> str:
        return f"req_total:{self.slot_tag}:{enc_req}"

    def req_active(self, enc_req: str) -> str:
        return f"req_active:{self.slot_tag}:{enc_req}"

    def req_applied(self, enc_req: str) -> str:
        return f"req_applied:{self.slot_tag}:{enc_req}"

    def req_agg_applied(self, enc_req: str) -> str:
        return f"req_agg_applied:{self.slot_tag}:{enc_req}"

    @property
    def reconcile_lock(self) -> str:
        return f"reconcile_held_lock:{self.slot_tag}"

    @property
    def reconcile_cutoff(self) -> str:
        return f"reconcile_cutoff:{self.slot_tag}"

    @property
    def reconcile_shadow(self) -> str:
        return f"reconcile_shadow:{self.slot_tag}"

    @property
    def reconcile_delta(self) -> str:
        return f"reconcile_delta:{self.slot_tag}"

    @property
    def reconcile_seen(self) -> str:
        return f"reconcile_seen:{self.slot_tag}"

    def routed_spend_total(self, day: str) -> str:
        return f"routed_spend_total:{self.slot_tag}:{day}"

    def routed_spend_log(self, day: str) -> str:
        return f"routed_spend_log:{self.slot_tag}:{day}"


_LUA_COMMON = """
local MAX_MICRO = 1000000000000000
local function parse_nonneg_int(raw)
    if raw == false or raw == nil then return nil end
    local s = tostring(raw)
    if string.match(s, "^%d+$") == nil then return nil end
    local n = tonumber(s)
    if n == nil or n < 0 or n > MAX_MICRO or n ~= n or n == math.huge or n ~= math.floor(n) then
        return nil
    end
    return n
end

local function parse_valid_day(day_s)
    if day_s == false or day_s == nil then return nil end
    local s = tostring(day_s)
    local y_s, m_s, d_s = string.match(s, "^(%d%d%d%d)(%d%d)(%d%d)$")
    if y_s == nil then return nil end
    local y = tonumber(y_s)
    local m = tonumber(m_s)
    local d = tonumber(d_s)
    if y < 2000 or y > 2099 or m < 1 or m > 12 or d < 1 then return nil end
    local mdays = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31}
    if m == 2 and ((y % 4 == 0 and y % 100 ~= 0) or (y % 400 == 0)) then
        mdays[2] = 29
    end
    if d > mdays[m] then return nil end
    return s
end

local function parse_item_key(item_k)
    if item_k == false or item_k == nil then return nil end
    local s = tostring(item_k)
    local req_s, hop_s = string.match(s, "^([^:]+):(%d+)$")
    if req_s == nil or req_s == "" then return nil end
    local hop = parse_nonneg_int(hop_s)
    if hop == nil or hop < 1 then return nil end
    return req_s, hop
end

local function parse_res_payload(raw)
    if raw == false or raw == nil then return nil end
    local r_s, day_s, ep_s, exp_s = string.match(
        tostring(raw), "^(%d+):(%d%d%d%d%d%d%d%d):(%d+):(%d+)$"
    )
    if r_s == nil then return nil end
    local r = parse_nonneg_int(r_s)
    local day = parse_valid_day(day_s)
    local ep = parse_nonneg_int(ep_s)
    local exp_ts = parse_nonneg_int(exp_s)
    if r == nil or day == nil or ep == nil or exp_ts == nil then return nil end
    return r, day, ep, exp_ts
end

local function parse_tombstone(raw)
    if raw == false or raw == nil then return nil end
    local st, m_s, day_s = string.match(
        tostring(raw), "^([a-z]+):(%d+):(%d%d%d%d%d%d%d%d)$"
    )
    if st ~= "settled" and st ~= "reaped" then return nil end
    local m = parse_nonneg_int(m_s)
    local day = parse_valid_day(day_s)
    if m == nil or day == nil then return nil end
    return st, m, day
end

local function parse_agg_payload(raw)
    if raw == false or raw == nil then return nil end
    local m_s, day_s = string.match(tostring(raw), "^(%d+):(%d%d%d%d%d%d%d%d)$")
    if m_s == nil then return nil end
    local m = parse_nonneg_int(m_s)
    local day = parse_valid_day(day_s)
    if m == nil or day == nil then return nil end
    return m, day
end
"""

_LUA_RESERVE = _LUA_COMMON + """
-- KEYS: [1:res, 2:settled, 3:held, 4:req_total, 5:req_active, 6:spend, 7:settled_log,
--        8:settled_agg_log, 9:res_exp, 10:epoch, 11:reconcile_cutoff, 12:held_delta,
--        13:spend_rebuild_lock, 14:spend_live_buf, 15:spend_agg_live_buf, 16:held_suspect]
-- ARGV: [1:usd_micro, 2:daily_cap, 3:req_cap, 4:day, 5:item_key, 6:orig_exp_ts]
local usd = parse_nonneg_int(ARGV[1])
local daily_cap = parse_nonneg_int(ARGV[2])
local req_cap = parse_nonneg_int(ARGV[3])
local day = parse_valid_day(ARGV[4])
local _, _ = parse_item_key(ARGV[5])
local orig_exp = parse_nonneg_int(ARGV[6])
if usd == nil or daily_cap == nil or req_cap == nil or day == nil
   or parse_item_key(ARGV[5]) == nil or orig_exp == nil then
    return {0, "INVALID_INPUT", 0, 0}
end

if redis.call("EXISTS", KEYS[16]) == 1 then
    return {0, "HELD_SUSPECT_FAIL_CLOSED", 0, 0}
end
if redis.call("EXISTS", KEYS[13]) == 1
   or redis.call("HLEN", KEYS[14]) > 0
   or redis.call("HLEN", KEYS[15]) > 0 then
    return {0, "SPEND_REBUILD_IN_PROGRESS", 0, 0}
end
if redis.call("EXISTS", KEYS[6]) == 0
   and (redis.call("EXISTS", KEYS[7]) == 1 or redis.call("EXISTS", KEYS[8]) == 1) then
    return {0, "SPEND_REBUILD_REQUIRED", 0, 0}
end

local held_raw = redis.call("GET", KEYS[3])
local spent_raw = redis.call("GET", KEYS[6])
local rt_raw = redis.call("GET", KEYS[4])
local act_raw = redis.call("GET", KEYS[5])
local ep_raw = redis.call("GET", KEYS[10])
local held = (held_raw == false) and 0 or parse_nonneg_int(held_raw)
local spent = (spent_raw == false) and 0 or parse_nonneg_int(spent_raw)
local req_total = (rt_raw == false) and 0 or parse_nonneg_int(rt_raw)
local req_active = (act_raw == false) and 0 or parse_nonneg_int(act_raw)
local cur_ep = (ep_raw == false) and 0 or parse_nonneg_int(ep_raw)
if held == nil or spent == nil or req_total == nil or req_active == nil or cur_ep == nil then
    return {0, "CORRUPTED_STATE", 0, 0}
end

local existing_res = redis.call("GET", KEYS[1])
if existing_res ~= false then
    local r, r_day, r_ep, r_exp = parse_res_payload(existing_res)
    if r == nil then return {0, "CORRUPTED_STATE", spent, held} end
    return {1, "IDEMPOTENT", spent, held}
end

local existing_tomb = redis.call("GET", KEYS[2])
if existing_tomb ~= false then
    local st, _, _ = parse_tombstone(existing_tomb)
    if st == nil then return {0, "CORRUPTED_STATE", spent, held} end
    return {0, "ALREADY_TERMINATED", spent, held}
end

if req_total + usd > req_cap then
    return {0, "PER_REQUEST_CAP", spent, held}
end
if spent + held + usd > daily_cap then
    return {0, "DAILY_BUDGET_CAP", spent, held}
end

local cutoff_raw = redis.call("GET", KEYS[11])
local cutoff = nil
if cutoff_raw ~= false then
    cutoff = parse_nonneg_int(cutoff_raw)
    if cutoff == nil then return {0, "CORRUPTED_STATE", spent, held} end
    local hd_raw = redis.call("GET", KEYS[12])
    if hd_raw ~= false and tonumber(hd_raw) == nil then
        return {0, "CORRUPTED_STATE", spent, held}
    end
end

local new_ep = redis.call("INCR", KEYS[10])
local new_held = redis.call("INCRBY", KEYS[3], usd)
redis.call("INCRBY", KEYS[4], usd)
redis.call("PERSIST", KEYS[4])
redis.call("INCR", KEYS[5])
redis.call("PERSIST", KEYS[5])
redis.call("SET", KEYS[1], usd .. ":" .. day .. ":" .. new_ep .. ":" .. orig_exp)
redis.call("ZADD", KEYS[9], orig_exp, ARGV[5])
if cutoff ~= nil then
    redis.call("INCRBY", KEYS[12], usd)
end
return {1, "RESERVED", spent, new_held}
"""

_LUA_SETTLE = _LUA_COMMON + """
-- KEYS:
--   1..12:  [res, settled, held, req_total, req_active, req_applied, req_agg_applied,
--            res_exp, epoch, reconcile_cutoff, reconcile_seen, held_delta]
--   13..18: [spend, settled_log, settled_agg_log, rebuild_lock, live_buf, agg_live_buf] for res_day
--   19..24: same 6 keys for cur_day
--   25..30: same 6 keys for adj_day (cur_day - 1)
--   31..36: same 6 keys for agg_day
-- ARGV: [1:actual_micro, 2:hop_str, 3:item_key, 4:cur_day, 5:enc_req, 6:adj_day,
--        7:peeked_agg_day, 8:peeked_res_day]
local actual = parse_nonneg_int(ARGV[1])
local hop = parse_nonneg_int(ARGV[2])
local req_k_part, item_hop = parse_item_key(ARGV[3])
local cur_day = parse_valid_day(ARGV[4])
local enc_req = ARGV[5]
local adj_day = parse_valid_day(ARGV[6])
local peeked_agg_day = parse_valid_day(ARGV[7])
local peeked_res_day = parse_valid_day(ARGV[8])
if actual == nil or hop == nil or hop < 1 or req_k_part == nil or cur_day == nil
   or adj_day == nil or peeked_agg_day == nil or peeked_res_day == nil
   or enc_req == nil or enc_req == "" or string.find(enc_req, ":") ~= nil then
    return {0, "INVALID_INPUT", 0, cur_day or "", 0, 0, 0}
end

-- Phase 1: Validate all persisted state before any write
local held_raw = redis.call("GET", KEYS[3])
local rt_raw = redis.call("GET", KEYS[4])
local act_raw = redis.call("GET", KEYS[5])
local prev_req_raw = redis.call("HGET", KEYS[6], ARGV[2])
local agg_raw = redis.call("GET", KEYS[7])
local sp_res_raw = redis.call("GET", KEYS[13])
local sp_cur_raw = redis.call("GET", KEYS[19])
local sp_adj_raw = redis.call("GET", KEYS[25])
local sp_agg_raw = redis.call("GET", KEYS[31])
local prev_log_res_raw = redis.call("HGET", KEYS[14], ARGV[3])
local prev_log_cur_raw = redis.call("HGET", KEYS[20], ARGV[3])
local prev_log_adj_raw = redis.call("HGET", KEYS[26], ARGV[3])
local prev_agg_log_raw = redis.call("HGET", KEYS[33], enc_req)
local cutoff_raw = redis.call("GET", KEYS[10])

local held = (held_raw == false) and 0 or parse_nonneg_int(held_raw)
local req_total = (rt_raw == false) and 0 or parse_nonneg_int(rt_raw)
local req_active = (act_raw == false) and 0 or parse_nonneg_int(act_raw)
local prev_req = (prev_req_raw == false) and nil or parse_nonneg_int(prev_req_raw)
local sp_res = (sp_res_raw == false) and 0 or parse_nonneg_int(sp_res_raw)
local sp_cur = (sp_cur_raw == false) and 0 or parse_nonneg_int(sp_cur_raw)
local sp_adj = (sp_adj_raw == false) and 0 or parse_nonneg_int(sp_adj_raw)
local sp_agg = (sp_agg_raw == false) and 0 or parse_nonneg_int(sp_agg_raw)

if held == nil or req_total == nil or req_active == nil or sp_res == nil
   or sp_cur == nil or sp_adj == nil or sp_agg == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
if prev_req_raw ~= false and prev_req == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
local prev_agg = 0
local agg_day = cur_day
if agg_raw ~= false then
    prev_agg, agg_day = parse_agg_payload(agg_raw)
    if prev_agg == nil then return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0} end
end
if prev_log_res_raw ~= false and parse_nonneg_int(prev_log_res_raw) == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
if prev_log_cur_raw ~= false and parse_nonneg_int(prev_log_cur_raw) == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
if prev_log_adj_raw ~= false and parse_nonneg_int(prev_log_adj_raw) == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
if prev_agg_log_raw ~= false and parse_nonneg_int(prev_agg_log_raw) == nil then
    return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0}
end
local cutoff = nil
if cutoff_raw ~= false then
    cutoff = parse_nonneg_int(cutoff_raw)
    if cutoff == nil then return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0} end
end

local res_val = redis.call("GET", KEYS[1])
local tomb = redis.call("GET", KEYS[2])
local r_res, res_day, created_ep, _ = nil, nil, nil, nil
local tomb_state, tomb_meta, tomb_day = nil, nil, nil

if res_val ~= false then
    r_res, res_day, created_ep, _ = parse_res_payload(res_val)
    if r_res == nil then return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0} end
elseif tomb ~= false then
    tomb_state, tomb_meta, tomb_day = parse_tombstone(tomb)
    if tomb_state == nil then return {0, "CORRUPTED_STATE", 0, cur_day, 0, 0, 0} end
end

-- Parameterized per-day rebuild check on a 6-key day bundle base index b
local function is_day_rebuilding(b)
    return (redis.call("EXISTS", KEYS[b + 3]) == 1)
        or (redis.call("HLEN", KEYS[b + 4]) > 0)
        or (redis.call("HLEN", KEYS[b + 5]) > 0)
        or (redis.call("EXISTS", KEYS[b]) == 0
            and (redis.call("EXISTS", KEYS[b + 1]) == 1 or redis.call("EXISTS", KEYS[b + 2]) == 1))
end

local function bundle_for_day(d)
    if d == cur_day then return 19 end
    if d == adj_day then return 25 end
    return 13
end

-- Verify peeked routing days match current Redis state before any return or mutation.
local resolved_hop_day = cur_day
if res_val ~= false then
    resolved_hop_day = res_day
elseif tomb ~= false then
    resolved_hop_day = tomb_day
elseif prev_log_cur_raw ~= false then
    resolved_hop_day = cur_day
elseif prev_log_adj_raw ~= false then
    resolved_hop_day = adj_day
end

if resolved_hop_day ~= peeked_res_day then
    return {0, "RETRY_KEYS", 0, cur_day, 0, 0, 0}
end
if agg_raw ~= false and agg_day ~= peeked_agg_day then
    return {0, "RETRY_KEYS", 0, cur_day, 0, 0, 0}
end

-- Fast idempotent exit for already-settled identical cost (preserving authoritative day)
if res_val == false and tomb ~= false and tomb_state == "settled" and tomb_meta == actual then
    local b_ref = bundle_for_day(tomb_day)
    local sp_ref = parse_nonneg_int(redis.call("GET", KEYS[b_ref]) or "0") or 0
    return {1, "ALREADY_SETTLED", 0, tomb_day, actual, sp_ref, held}
end
local fallback_conflict_day = nil
if res_val == false and tomb == false then
    if prev_log_cur_raw ~= false then
        if tonumber(prev_log_cur_raw) == actual then
            return {1, "ALREADY_SETTLED", 0, cur_day, actual, sp_cur, held}
        end
        fallback_conflict_day = cur_day
    elseif prev_log_adj_raw ~= false then
        if tonumber(prev_log_adj_raw) == actual then
            return {1, "ALREADY_SETTLED", 0, adj_day, actual, sp_adj, held}
        end
        fallback_conflict_day = adj_day
    end
end

-- Phase 2: Atomic transitions
local target_day = fallback_conflict_day or cur_day
local hp_b = bundle_for_day(target_day)
local r_to_release = 0
local overrun = 0
local base_status = (fallback_conflict_day ~= nil) and "CONFLICT_CORRECTED" or "FALLBACK_SETTLED"

if res_val ~= false then
    target_day = res_day
    hp_b = bundle_for_day(res_day)
    r_to_release = r_res
    overrun = math.max(0, actual - r_res)
    base_status = "SETTLED"
    held = math.max(0, held - r_res)
    redis.call("SET", KEYS[3], held)

    if req_active > 1 then
        req_active = req_active - 1
        redis.call("SET", KEYS[5], req_active)
    else
        req_active = 0
        redis.call("DEL", KEYS[5])
    end

    if cutoff ~= nil then
        if created_ep > cutoff or redis.call("SISMEMBER", KEYS[11], ARGV[3]) == 1 then
            redis.call("INCRBY", KEYS[12], -r_res)
        end
    end
    redis.call("DEL", KEYS[1])
    redis.call("ZREM", KEYS[8], ARGV[3])
elseif tomb ~= false then
    target_day = tomb_day
    hp_b = bundle_for_day(tomb_day)
    if tomb_state == "reaped" then
        overrun = math.max(0, actual - tomb_meta)
        base_status = "LATE_SETTLED"
    else
        overrun = math.max(0, actual - tomb_meta)
        base_status = "CONFLICT_CORRECTED"
    end
end

local spend_k = KEYS[hp_b]
local log_k = KEYS[hp_b + 1]
local live_buf_k = KEYS[hp_b + 4]

-- Compute request-level delta and aggregate absorption
local delta_req = (prev_req == nil) and actual or (actual - prev_req)
local absorb = 0
if prev_agg > 0 and delta_req > 0 then
    absorb = math.min(prev_agg, delta_req)
end

redis.call("HSET", KEYS[6], ARGV[2], actual)
req_total = math.max(0, req_total - r_to_release + delta_req - absorb)
redis.call("SET", KEYS[4], req_total)

local new_agg = prev_agg - absorb
if new_agg <= 0 then
    redis.call("DEL", KEYS[7])
else
    redis.call("SET", KEYS[7], new_agg .. ":" .. agg_day)
end

if req_active <= 0 then
    redis.call("EXPIRE", KEYS[4], 604800)
    redis.call("EXPIRE", KEYS[6], 604800)
    if new_agg > 0 then redis.call("EXPIRE", KEYS[7], 604800) end
else
    redis.call("PERSIST", KEYS[4])
    redis.call("PERSIST", KEYS[6])
    if new_agg > 0 then redis.call("PERSIST", KEYS[7]) end
end

local rebuilding = is_day_rebuilding(hp_b)
local d_status = "APPLIED"
if rebuilding then
    redis.call("HSET", live_buf_k, ARGV[3], actual)
    redis.call("PERSIST", live_buf_k)
    d_status = "BUFFERED"
else
    local prev_day_raw = redis.call("HGET", log_k, ARGV[3])
    if prev_day_raw == false then
        redis.call("HSET", log_k, ARGV[3], actual)
        redis.call("EXPIRE", log_k, 604800)
        local cur_sp = tonumber(redis.call("GET", spend_k) or "0")
        redis.call("SET", spend_k, cur_sp + actual, "EX", 604800)
    else
        local prev_day_num = tonumber(prev_day_raw)
        if prev_day_num ~= actual then
            redis.call("HSET", log_k, ARGV[3], actual)
            local cur_sp = tonumber(redis.call("GET", spend_k) or "0")
            redis.call("SET", spend_k, math.max(0, cur_sp + (actual - prev_day_num)), "EX", 604800)
            d_status = "CONFLICT_CORRECTED"
        end
    end
end

if absorb > 0 then
    -- Check agg_day's OWN rebuild state (bundle 31..36), independent of res_day/cur_day.
    local agg_rebuilding = is_day_rebuilding(31)
    if agg_rebuilding then
        redis.call("HSET", KEYS[36], enc_req, new_agg)
        redis.call("PERSIST", KEYS[36])
    else
        local prev_agg_log_num = (prev_agg_log_raw == false) and 0 or tonumber(prev_agg_log_raw)
        local agg_delta = new_agg - prev_agg_log_num
        if new_agg == 0 then
            redis.call("HDEL", KEYS[33], enc_req)
        else
            redis.call("HSET", KEYS[33], enc_req, new_agg)
            redis.call("EXPIRE", KEYS[33], 604800)
        end
        local sp_a = tonumber(redis.call("GET", KEYS[31]) or "0")
        redis.call("SET", KEYS[31], math.max(0, sp_a + agg_delta), "EX", 604800)
    end
end

redis.call("SET", KEYS[2], "settled:" .. actual .. ":" .. target_day, "EX", 604800)
redis.call("INCR", KEYS[9])
local final_status = (d_status == "CONFLICT_CORRECTED") and "CONFLICT_CORRECTED" or base_status
local final_spend = tonumber(redis.call("GET", spend_k) or "0")
return {1, final_status, overrun, target_day, actual, final_spend, held}
"""

_LUA_REAP_ITEM = _LUA_COMMON + """
-- KEYS: [1:res, 2:settled, 3:held, 4:req_total, 5:req_active, 6:req_applied,
--        7:req_agg_applied, 8:res_exp, 9:epoch, 10:reconcile_cutoff,
--        11:reconcile_seen, 12:held_delta]
-- ARGV: [1:item_key, 2:now_ts]
local _, _ = parse_item_key(ARGV[1])
local now_ts = parse_nonneg_int(ARGV[2])
if parse_item_key(ARGV[1]) == nil or now_ts == nil then
    return {0, "INVALID_INPUT"}
end

local res_val = redis.call("GET", KEYS[1])
if res_val == false then
    redis.call("ZREM", KEYS[8], ARGV[1])
    return {0, "NOT_FOUND"}
end

local r, day, created_ep, orig_exp = parse_res_payload(res_val)
if r == nil then return {0, "CORRUPTED_STATE"} end
if orig_exp > now_ts then
    return {0, "NOT_EXPIRED"}
end

local held_raw = redis.call("GET", KEYS[3])
local rt_raw = redis.call("GET", KEYS[4])
local act_raw = redis.call("GET", KEYS[5])
local cutoff_raw = redis.call("GET", KEYS[10])
local held = (held_raw == false) and 0 or parse_nonneg_int(held_raw)
local req_total = (rt_raw == false) and 0 or parse_nonneg_int(rt_raw)
local req_active = (act_raw == false) and 0 or parse_nonneg_int(act_raw)
if held == nil or req_total == nil or req_active == nil then
    return {0, "CORRUPTED_STATE"}
end
local cutoff = nil
if cutoff_raw ~= false then
    cutoff = parse_nonneg_int(cutoff_raw)
    if cutoff == nil then return {0, "CORRUPTED_STATE"} end
end

local new_held = math.max(0, held - r)
redis.call("SET", KEYS[3], new_held)
local new_rt = math.max(0, req_total - r)
redis.call("SET", KEYS[4], new_rt)

if req_active > 1 then
    redis.call("SET", KEYS[5], req_active - 1)
    redis.call("PERSIST", KEYS[4])
    redis.call("PERSIST", KEYS[6])
    if redis.call("EXISTS", KEYS[7]) == 1 then redis.call("PERSIST", KEYS[7]) end
else
    redis.call("DEL", KEYS[5])
    redis.call("EXPIRE", KEYS[4], 604800)
    if redis.call("EXISTS", KEYS[6]) == 1 then redis.call("EXPIRE", KEYS[6], 604800) end
    if redis.call("EXISTS", KEYS[7]) == 1 then redis.call("EXPIRE", KEYS[7], 604800) end
end

if cutoff ~= nil then
    if created_ep > cutoff or redis.call("SISMEMBER", KEYS[11], ARGV[1]) == 1 then
        redis.call("INCRBY", KEYS[12], -r)
    end
end

redis.call("DEL", KEYS[1])
redis.call("ZREM", KEYS[8], ARGV[1])
redis.call("SET", KEYS[2], "reaped:" .. r .. ":" .. day, "EX", 604800)
redis.call("INCR", KEYS[9])
return {1, "REAPED"}
"""

_LUA_TENANT_INDEX_CLEANUP = _LUA_COMMON + """
-- KEYS: [1:res_exp_tenants_z]
-- ARGV: [1:enc_tid, 2:observed_score]
if ARGV[1] == nil or ARGV[1] == "" then return 0 end
local obs = tonumber(ARGV[2])
if obs == nil or obs ~= obs then return 0 end
local cur = redis.call("ZSCORE", KEYS[1], ARGV[1])
if cur ~= false and tonumber(cur) <= obs then
    return redis.call("ZREM", KEYS[1], ARGV[1])
end
return 0
"""

_LUA_RECORD_ROUTED_FOR_JUDGE = _LUA_COMMON + """
-- KEYS: [1:routed_spend_total, 2:routed_spend_log]
-- ARGV: [1:global_item_key, 2:actual_micro]
local gkey = ARGV[1]
local actual = parse_nonneg_int(ARGV[2])
if gkey == nil or string.match(gkey, "^[^:]+:[^:]+:%d+$") == nil or actual == nil then
    return {0, "INVALID_INPUT"}
end

local tot_raw = redis.call("GET", KEYS[1])
local tot = (tot_raw == false) and 0 or parse_nonneg_int(tot_raw)
local prev_raw = redis.call("HGET", KEYS[2], gkey)
local prev = (prev_raw == false) and nil or parse_nonneg_int(prev_raw)
if tot == nil or (prev_raw ~= false and prev == nil) then
    return {0, "CORRUPTED_STATE"}
end

if prev == nil then
    redis.call("HSET", KEYS[2], gkey, actual)
    redis.call("EXPIRE", KEYS[2], 604800)
    redis.call("SET", KEYS[1], tot + actual, "EX", 604800)
    return {1, actual}
end
if prev ~= actual then
    redis.call("HSET", KEYS[2], gkey, actual)
    redis.call("EXPIRE", KEYS[2], 604800)
    redis.call("SET", KEYS[1], math.max(0, tot + (actual - prev)), "EX", 604800)
    return {1, actual - prev}
end
return {0, 0}
"""

_LUA_REBUILD_INIT = _LUA_COMMON + """
-- KEYS: [1:spend, 2:settled_log, 3:settled_agg_log, 4:lock, 5:gen,
--        6:shadow, 7:scans_done, 8:live_buf, 9:agg_live_buf]
-- ARGV: [1:uuid_token]
if ARGV[1] == nil or ARGV[1] == "" or string.find(ARGV[1], ":") ~= nil then
    return {0, "INVALID_INPUT", ""}
end
if redis.call("EXISTS", KEYS[1]) == 1 then
    return {0, "ALREADY_PRESENT", ""}
end
local has_data = (redis.call("EXISTS", KEYS[2]) == 1)
    or (redis.call("EXISTS", KEYS[3]) == 1)
    or (redis.call("HLEN", KEYS[8]) > 0)
    or (redis.call("HLEN", KEYS[9]) > 0)
if not has_data then
    return {0, "NO_LOG", ""}
end
if redis.call("EXISTS", KEYS[4]) == 1 then
    return {0, "LOCKED", ""}
end

local gen = redis.call("INCR", KEYS[5])
local token_gen = ARGV[1] .. ":" .. gen
redis.call("SET", KEYS[4], token_gen, "EX", 30)
redis.call("DEL", KEYS[7])
redis.call("SET", KEYS[6], 0, "EX", 120)
return {1, "STARTED", token_gen}
"""

_LUA_REBUILD_SCAN_BATCH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:shadow]
-- ARGV: [1:token_gen, 2..N:costs]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
local cur_shadow = parse_nonneg_int(redis.call("GET", KEYS[2]) or "0")
if cur_shadow == nil then return {0, "CORRUPTED_STATE"} end

local batch_sum = 0
for i = 2, #ARGV do
    local c = parse_nonneg_int(ARGV[i])
    if c == nil then return {0, "INVALID_INPUT"} end
    batch_sum = batch_sum + c
    if cur_shadow + batch_sum > MAX_MICRO then return {0, "CORRUPTED_STATE"} end
end

redis.call("EXPIRE", KEYS[1], 30)
redis.call("SET", KEYS[2], cur_shadow + batch_sum, "EX", 120)
return {1, batch_sum}
"""

_LUA_REBUILD_HEARTBEAT = """
-- KEYS: [1:lock, 2:shadow, 3:scans_done]
-- ARGV: [1:token_gen]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
redis.call("EXPIRE", KEYS[1], 30)
if redis.call("EXISTS", KEYS[2]) == 1 then redis.call("EXPIRE", KEYS[2], 120) end
if redis.call("EXISTS", KEYS[3]) == 1 and redis.call("GET", KEYS[3]) == ARGV[1] then
    redis.call("EXPIRE", KEYS[3], 120)
end
return {1, "HEARTBEAT_OK"}
"""

_LUA_REBUILD_MARK_SCANS_DONE = """
-- KEYS: [1:lock, 2:scans_done, 3:shadow]
-- ARGV: [1:token_gen]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
redis.call("EXPIRE", KEYS[1], 30)
redis.call("EXPIRE", KEYS[3], 120)
redis.call("SET", KEYS[2], ARGV[1], "EX", 120)
return {1, "SCANS_DONE"}
"""

_LUA_REBUILD_MERGE_BATCH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:shadow, 3:settled_log, 4:live_buf, 5:scans_done]
-- ARGV: [1:token_gen, 2..:item_key, expected_raw]
if ARGV[1] == nil or ARGV[1] == "" or (#ARGV - 1) % 2 ~= 0 or #ARGV < 3 then
    return {0, "INVALID_INPUT"}
end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
if redis.call("GET", KEYS[5]) ~= ARGV[1] then return {0, "SCANS_INCOMPLETE"} end
local cur_shadow = parse_nonneg_int(redis.call("GET", KEYS[2]))
if cur_shadow == nil then return {0, "CORRUPTED_STATE"} end

local seen = {}
local parsed = {}
local running = cur_shadow
for i = 2, #ARGV, 2 do
    local item_key = ARGV[i]
    local expected_raw = ARGV[i + 1]
    if parse_item_key(item_key) == nil or seen[item_key] then return {0, "INVALID_INPUT"} end
    seen[item_key] = true
    local expected_num = parse_nonneg_int(expected_raw)
    if expected_num == nil then return {0, "INVALID_INPUT"} end

    local cur_buf = redis.call("HGET", KEYS[4], item_key)
    if cur_buf == false or tostring(cur_buf) ~= tostring(expected_raw) then
        return {0, "STALE_BATCH"}
    end
    local prev_raw = redis.call("HGET", KEYS[3], item_key)
    local prev = (prev_raw == false) and 0 or parse_nonneg_int(prev_raw)
    if prev == nil then return {0, "CORRUPTED_STATE"} end

    running = running + (expected_num - prev)
    parsed[#parsed + 1] = {item_key, expected_num}
end
if running < 0 or running > MAX_MICRO then return {0, "CORRUPTED_STATE"} end

redis.call("EXPIRE", KEYS[1], 30)
redis.call("EXPIRE", KEYS[5], 120)
for _, entry in ipairs(parsed) do
    redis.call("HSET", KEYS[3], entry[1], entry[2])
    redis.call("HDEL", KEYS[4], entry[1])
end
redis.call("SET", KEYS[2], running, "EX", 120)
return {1, redis.call("HLEN", KEYS[4])}
"""

_LUA_REBUILD_MERGE_AGG_BATCH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:shadow, 3:settled_agg_log, 4:agg_live_buf, 5:scans_done]
-- ARGV: [1:token_gen, 2..:enc_req, expected_raw]
if ARGV[1] == nil or ARGV[1] == "" or (#ARGV - 1) % 2 ~= 0 or #ARGV < 3 then
    return {0, "INVALID_INPUT"}
end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
if redis.call("GET", KEYS[5]) ~= ARGV[1] then return {0, "SCANS_INCOMPLETE"} end
local cur_shadow = parse_nonneg_int(redis.call("GET", KEYS[2]))
if cur_shadow == nil then return {0, "CORRUPTED_STATE"} end

local seen = {}
local parsed = {}
local running = cur_shadow
for i = 2, #ARGV, 2 do
    local enc_req = ARGV[i]
    local expected_raw = ARGV[i + 1]
    if enc_req == "" or string.find(enc_req, ":") ~= nil or seen[enc_req] then
        return {0, "INVALID_INPUT"}
    end
    seen[enc_req] = true
    local expected_num = parse_nonneg_int(expected_raw)
    if expected_num == nil then return {0, "INVALID_INPUT"} end

    local cur_buf = redis.call("HGET", KEYS[4], enc_req)
    if cur_buf == false or tostring(cur_buf) ~= tostring(expected_raw) then
        return {0, "STALE_BATCH"}
    end
    local prev_raw = redis.call("HGET", KEYS[3], enc_req)
    local prev = (prev_raw == false) and 0 or parse_nonneg_int(prev_raw)
    if prev == nil then return {0, "CORRUPTED_STATE"} end

    running = running + (expected_num - prev)
    parsed[#parsed + 1] = {enc_req, expected_num}
end
if running < 0 or running > MAX_MICRO then return {0, "CORRUPTED_STATE"} end

redis.call("EXPIRE", KEYS[1], 30)
redis.call("EXPIRE", KEYS[5], 120)
for _, entry in ipairs(parsed) do
    local enc_req, target = entry[1], entry[2]
    if target == 0 then
        redis.call("HDEL", KEYS[3], enc_req)
    else
        redis.call("HSET", KEYS[3], enc_req, target)
    end
    redis.call("HDEL", KEYS[4], enc_req)
end
redis.call("SET", KEYS[2], running, "EX", 120)
return {1, redis.call("HLEN", KEYS[4])}
"""

_LUA_REBUILD_FINALIZE = _LUA_COMMON + """
-- KEYS: [1:lock, 2:shadow, 3:spend, 4:settled_log, 5:settled_agg_log,
--        6:live_buf, 7:agg_live_buf, 8:scans_done]
-- ARGV: [1:token_gen]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
if redis.call("GET", KEYS[8]) ~= ARGV[1] then return {0, "SCANS_INCOMPLETE"} end
if redis.call("HLEN", KEYS[6]) > 0 or redis.call("HLEN", KEYS[7]) > 0 then
    redis.call("EXPIRE", KEYS[1], 30)
    return {0, "MORE_LIVE_ITEMS"}
end
local final_spend = parse_nonneg_int(redis.call("GET", KEYS[2]) or "0")
if final_spend == nil then return {0, "CORRUPTED_STATE"} end

redis.call("SET", KEYS[3], final_spend, "EX", 604800)
if redis.call("EXISTS", KEYS[4]) == 1 then redis.call("EXPIRE", KEYS[4], 604800) end
if redis.call("EXISTS", KEYS[5]) == 1 then redis.call("EXPIRE", KEYS[5], 604800) end
redis.call("DEL", KEYS[1], KEYS[2], KEYS[6], KEYS[7], KEYS[8])
return {1, final_spend}
"""

_LUA_RECONCILE_HELD_INIT = _LUA_COMMON + """
-- KEYS: [1:epoch, 2:lock, 3:cutoff, 4:shadow, 5:delta, 6:seen]
-- ARGV: [1:token]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("SET", KEYS[2], ARGV[1], "NX", "EX", 30) == false then
    return {0, "LOCKED"}
end
local cutoff = redis.call("INCR", KEYS[1])
redis.call("SET", KEYS[3], cutoff, "EX", 300)
redis.call("SET", KEYS[4], 0, "EX", 300)
redis.call("SET", KEYS[5], 0, "EX", 300)
redis.call("DEL", KEYS[6])
return {1, cutoff}
"""

_LUA_RECONCILE_HELD_SCAN_BATCH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:cutoff, 3:shadow, 4:seen, 5:res_exp, 6..:res_keys]
-- ARGV: [1:token, 2..:item_keys]
if ARGV[1] == nil or ARGV[1] == "" or (#KEYS - 5) ~= (#ARGV - 1) then
    return {0, "INVALID_INPUT"}
end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
local cutoff = parse_nonneg_int(redis.call("GET", KEYS[2]))
local shadow = parse_nonneg_int(redis.call("GET", KEYS[3]))
if cutoff == nil or shadow == nil then return {0, "CORRUPTED_STATE"} end

local parsed = {}
local added = 0
for i = 6, #KEYS do
    local item_key = ARGV[i - 4]
    if parse_item_key(item_key) == nil then return {0, "INVALID_INPUT"} end
    local val = redis.call("GET", KEYS[i])
    if val ~= false then
        local r, _, ep, orig_exp = parse_res_payload(val)
        if r == nil then return {0, "CORRUPTED_STATE"} end
        parsed[#parsed + 1] = {item_key, r, ep, orig_exp}
    end
end

redis.call("EXPIRE", KEYS[1], 30)
redis.call("EXPIRE", KEYS[2], 300)
for _, entry in ipairs(parsed) do
    local item_key, r, ep, orig_exp = entry[1], entry[2], entry[3], entry[4]
    if redis.call("ZSCORE", KEYS[5], item_key) == false then
        redis.call("ZADD", KEYS[5], orig_exp, item_key)
    end
    if ep <= cutoff and redis.call("SADD", KEYS[4], item_key) == 1 then
        added = added + r
    end
end
redis.call("EXPIRE", KEYS[4], 300)
redis.call("SET", KEYS[3], shadow + added, "EX", 300)
return {1, added}
"""

_LUA_RECONCILE_HELD_PRUNE_BATCH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:res_exp, 3..:res_keys]
-- ARGV: [1:token, 2..:item_keys]
if ARGV[1] == nil or ARGV[1] == "" or (#KEYS - 2) ~= (#ARGV - 1) then
    return {0, "INVALID_INPUT"}
end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
for i = 2, #ARGV do
    if parse_item_key(ARGV[i]) == nil then return {0, "INVALID_INPUT"} end
end
redis.call("EXPIRE", KEYS[1], 30)
local pruned = 0
for i = 3, #KEYS do
    if redis.call("EXISTS", KEYS[i]) == 0 then
        pruned = pruned + redis.call("ZREM", KEYS[2], ARGV[i - 1])
    end
end
return {1, pruned}
"""

_LUA_RECONCILE_HELD_FINISH = _LUA_COMMON + """
-- KEYS: [1:lock, 2:cutoff, 3:shadow, 4:delta, 5:seen, 6:held, 7:epoch, 8:held_suspect]
-- ARGV: [1:token]
if ARGV[1] == nil or ARGV[1] == "" then return {0, "INVALID_INPUT"} end
if redis.call("GET", KEYS[1]) ~= ARGV[1] then return {0, "LOST_LOCK"} end
local shadow = parse_nonneg_int(redis.call("GET", KEYS[3]))
local delta_raw = redis.call("GET", KEYS[4])
local delta = (delta_raw == false) and 0 or tonumber(delta_raw)
if shadow == nil or delta == nil or delta ~= delta or delta ~= math.floor(delta) then
    return {0, "CORRUPTED_STATE"}
end
local final_held = math.max(0, shadow + delta)
if final_held > MAX_MICRO then return {0, "CORRUPTED_STATE"} end

redis.call("SET", KEYS[6], final_held)
redis.call("INCR", KEYS[7])
redis.call("DEL", KEYS[1], KEYS[2], KEYS[3], KEYS[4], KEYS[5], KEYS[8])
return {1, final_held}
"""

_LUA_RECONCILE_HELD_ABORT = """
-- KEYS: [1:lock, 2:cutoff, 3:shadow, 4:delta, 5:seen]
-- ARGV: [1:token]
if ARGV[1] ~= nil and ARGV[1] ~= "" and redis.call("GET", KEYS[1]) == ARGV[1] then
    redis.call("DEL", KEYS[1], KEYS[2], KEYS[3], KEYS[4], KEYS[5])
    return 1
end
return 0
"""

_LUA_RECONCILE_DB_HOP = _LUA_COMMON + """
-- KEYS: [1:spend_day, 2:settled_log_day, 3:settled_agg_log_day,
--        4:req_total, 5:req_active, 6:req_applied, 7:res_key,
--        8:settled_tombstone, 9:spend_rebuild_lock, 10:live_buf_day, 11:agg_live_buf_day]
-- ARGV: [1:item_key, 2:hop_str, 3:pg_cost_micro, 4:day]
local _, _ = parse_item_key(ARGV[1])
local hop = parse_nonneg_int(ARGV[2])
local pg_cost = parse_nonneg_int(ARGV[3])
local day = parse_valid_day(ARGV[4])
if parse_item_key(ARGV[1]) == nil or hop == nil or hop < 1 or pg_cost == nil or day == nil then
    return {0, "INVALID_INPUT", 0}
end

local rebuilding = (redis.call("EXISTS", KEYS[9]) == 1)
    or (redis.call("HLEN", KEYS[10]) > 0)
    or (redis.call("HLEN", KEYS[11]) > 0)
    or (redis.call("EXISTS", KEYS[1]) == 0
        and (redis.call("EXISTS", KEYS[2]) == 1 or redis.call("EXISTS", KEYS[3]) == 1))
if rebuilding then
    return {0, "REBUILD_ACTIVE", 0}
end

local sp_raw = redis.call("GET", KEYS[1])
local prev_log_raw = redis.call("HGET", KEYS[2], ARGV[1])
local rt_raw = redis.call("GET", KEYS[4])
local act_raw = redis.call("GET", KEYS[5])
local prev_req_raw = redis.call("HGET", KEYS[6], ARGV[2])

local sp = (sp_raw == false) and 0 or parse_nonneg_int(sp_raw)
local prev_log = (prev_log_raw == false) and nil or parse_nonneg_int(prev_log_raw)
local rt = (rt_raw == false) and 0 or parse_nonneg_int(rt_raw)
local act = (act_raw == false) and 0 or parse_nonneg_int(act_raw)
local prev_req = (prev_req_raw == false) and nil or parse_nonneg_int(prev_req_raw)
if sp == nil or (prev_log_raw ~= false and prev_log == nil) or rt == nil or act == nil
   or (prev_req_raw ~= false and prev_req == nil) then
    return {0, "CORRUPTED_STATE", 0}
end

local added_day = 0
local discrepancy = 0
if prev_log == nil then
    redis.call("HSET", KEYS[2], ARGV[1], pg_cost)
    redis.call("EXPIRE", KEYS[2], 604800)
    redis.call("SET", KEYS[1], sp + pg_cost, "EX", 604800)
    added_day = pg_cost
elseif prev_log ~= pg_cost then
    discrepancy = 1
end

if redis.call("EXISTS", KEYS[7]) == 0 and prev_req == nil then
    redis.call("HSET", KEYS[6], ARGV[2], pg_cost)
    redis.call("SET", KEYS[4], rt + pg_cost)
    if act <= 0 then
        redis.call("EXPIRE", KEYS[4], 604800)
        redis.call("EXPIRE", KEYS[6], 604800)
    else
        redis.call("PERSIST", KEYS[4])
        redis.call("PERSIST", KEYS[6])
    end
end

redis.call("SET", KEYS[8], "settled:" .. pg_cost .. ":" .. day, "NX", "EX", 604800)
return {1, added_day, discrepancy}
"""

_LUA_RECONCILE_DB_AGG = _LUA_COMMON + """
-- KEYS: [1:req_total, 2:req_active, 3:req_applied, 4:req_agg_applied,
--        5:spend_req, 6:settled_agg_log_req, 7:spend_agg, 8:settled_agg_log_agg,
--        9:settled_log_req, 10:spend_rebuild_lock, 11:live_buf_req, 12:agg_live_buf_req,
--        13:spend_agg_rebuild_lock, 14:live_buf_agg, 15:agg_live_buf_agg,
--        16:settled_log_agg]
-- ARGV: [1:enc_req, 2:pg_req_cost_micro, 3:req_day]
local enc_req = ARGV[1]
local pg_cost = parse_nonneg_int(ARGV[2])
local req_day = parse_valid_day(ARGV[3])
if enc_req == nil or enc_req == "" or string.find(enc_req, ":") ~= nil
   or pg_cost == nil or req_day == nil then
    return {0, "INVALID_INPUT"}
end

local rebuilding = (redis.call("EXISTS", KEYS[10]) == 1)
    or (redis.call("EXISTS", KEYS[13]) == 1)
    or (redis.call("HLEN", KEYS[11]) > 0)
    or (redis.call("HLEN", KEYS[12]) > 0)
    or (redis.call("HLEN", KEYS[14]) > 0)
    or (redis.call("HLEN", KEYS[15]) > 0)
    or (redis.call("EXISTS", KEYS[5]) == 0
        and (redis.call("EXISTS", KEYS[9]) == 1 or redis.call("EXISTS", KEYS[6]) == 1))
    or (redis.call("EXISTS", KEYS[7]) == 0
        and (redis.call("EXISTS", KEYS[16]) == 1 or redis.call("EXISTS", KEYS[8]) == 1))
if rebuilding then
    return {0, "REBUILD_ACTIVE"}
end

local act_raw = redis.call("GET", KEYS[2])
local act = (act_raw == false) and 0 or parse_nonneg_int(act_raw)
if act == nil then return {0, "CORRUPTED_STATE"} end
if act > 0 then return {0, "ACTIVE_HOLDS_PRESENT"} end

local known_hops = 0
for _, v in ipairs(redis.call("HVALS", KEYS[3])) do
    local hv = parse_nonneg_int(v)
    if hv == nil then return {0, "CORRUPTED_STATE"} end
    known_hops = known_hops + hv
end

local rt_raw = redis.call("GET", KEYS[1])
local rt = (rt_raw == false) and 0 or parse_nonneg_int(rt_raw)
local agg_raw = redis.call("GET", KEYS[4])
local prev_agg, agg_day = 0, req_day
if agg_raw ~= false then
    prev_agg, agg_day = parse_agg_payload(agg_raw)
end
local sp_req_raw = redis.call("GET", KEYS[5])
local sp_agg_raw = redis.call("GET", KEYS[7])
local prev_log_req_agg_raw = redis.call("HGET", KEYS[6], enc_req)
local prev_log_agg_agg_raw = redis.call("HGET", KEYS[8], enc_req)
local sp_req = (sp_req_raw == false) and 0 or parse_nonneg_int(sp_req_raw)
local sp_agg = (sp_agg_raw == false) and 0 or parse_nonneg_int(sp_agg_raw)
if rt == nil or prev_agg == nil or sp_req == nil or sp_agg == nil then
    return {0, "CORRUPTED_STATE"}
end
if (prev_log_req_agg_raw ~= false and parse_nonneg_int(prev_log_req_agg_raw) == nil)
   or (prev_log_agg_agg_raw ~= false and parse_nonneg_int(prev_log_agg_agg_raw) == nil) then
    return {0, "CORRUPTED_STATE"}
end

local needed_agg = math.max(0, pg_cost - known_hops)
local delta = needed_agg - prev_agg
if delta == 0 then return {1, 0} end

redis.call("SET", KEYS[1], math.max(0, rt + delta), "EX", 604800)
if needed_agg == 0 then
    redis.call("DEL", KEYS[4])
else
    redis.call("SET", KEYS[4], needed_agg .. ":" .. agg_day, "EX", 604800)
end

local use_req_day = (agg_day == req_day)
local log_k = use_req_day and KEYS[6] or KEYS[8]
local sp_k = use_req_day and KEYS[5] or KEYS[7]
local cur_sp = use_req_day and sp_req or sp_agg
if needed_agg == 0 then
    redis.call("HDEL", log_k, enc_req)
else
    redis.call("HSET", log_k, enc_req, needed_agg)
    redis.call("EXPIRE", log_k, 604800)
end
redis.call("SET", sp_k, math.max(0, cur_sp + delta), "EX", 604800)
return {1, delta}
"""


def _decode_str(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8")
    return str(raw)


class RedisBudgetGuard:
    """Atomic Redis Lua micro-USD budget guard with reaper, rebuild, and DB reconciliation."""

    def __init__(
        self,
        redis_client: Any | None = None,
        *,
        reservation_ttl_s: int = DEFAULT_RESERVATION_TTL_S,
        redis_timeout_s: float = 1.0,
        default_limits: BudgetLimits | None = None,
    ) -> None:
        if isinstance(reservation_ttl_s, bool) or reservation_ttl_s < 1:
            raise ValueError("reservation_ttl_s must be a positive integer")
        if isinstance(redis_timeout_s, bool) or redis_timeout_s <= 0.0:
            raise ValueError("redis_timeout_s must be positive")
        self._redis = redis_client
        self._reservation_ttl_s = reservation_ttl_s
        self._redis_timeout_s = float(redis_timeout_s)
        self._default_limits = default_limits or BudgetLimits()
        self._scripts: dict[str, Any] = {}
        self._reap_tenant_cursor: int = 0

    @staticmethod
    def _day_bundle(keys: _ScopeKeys, day: str) -> list[str]:
        return [
            keys.spend(day),
            keys.settled_log(day),
            keys.settled_agg_log(day),
            keys.spend_rebuild_lock(day),
            keys.spend_live_buf(day),
            keys.spend_agg_live_buf(day),
        ]

    async def _run_lua(self, name: str, script_src: str, keys: list[str], args: list[Any]) -> Any:
        assert self._redis is not None
        script = self._scripts.get(name)
        if script is None:
            script = self._redis.register_script(script_src)
            self._scripts[name] = script
        return await asyncio.wait_for(
            script(keys=keys, args=args), timeout=self._redis_timeout_s
        )

    async def _redis_call(self, coro: Any) -> Any:
        return await asyncio.wait_for(coro, timeout=self._redis_timeout_s)

    def _update_burn_metric(self, spent_micro: int, held_micro: int, daily_cap_micro: int) -> None:
        if daily_cap_micro > 0:
            ratio = min(1.0, max(0.0, (spent_micro + held_micro) / float(daily_cap_micro)))
            BUDGET_BURN_RATIO.set(ratio)

    async def reserve(
        self,
        tenant_id: str,
        request_id: str,
        hop: int,
        usd: float,
        *,
        limits: BudgetLimits | None = None,
        now_ts: float | None = None,
    ) -> bool:
        """Reserve worst-case micro-USD atomically; zero-cost allowed if Redis unavailable."""
        t0 = time.perf_counter()
        try:
            usd_micro = usd_to_micro(usd)
        except ValueError:
            BUDGET_EVENTS.labels(outcome="invalid_input").inc()
            return False

        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            BUDGET_EVENTS.labels(outcome="invalid_input").inc()
            return False

        try:
            enc_tid = encode_key_component(tenant_id)
            keys = _ScopeKeys.for_tenant(tenant_id)
        except ValueError:
            BUDGET_EVENTS.labels(outcome="invalid_input").inc()
            return False

        eff = limits or self._default_limits
        try:
            daily_cap_micro = usd_to_micro(eff.daily_budget_usd)
            req_cap_micro = usd_to_micro(eff.per_request_cap_usd)
        except ValueError:
            BUDGET_EVENTS.labels(outcome="invalid_input").inc()
            return False

        if self._redis is None:
            if usd_micro == 0:
                BUDGET_EVENTS.labels(outcome="zero_cost_allowed").inc()
                return True
            BUDGET_EVENTS.labels(outcome="denied_redis_unavailable").inc()
            return False

        try:
            return await self._reserve_scope(
                keys=keys,
                enc_scope_id=enc_tid,
                register_in_tenants_z=True,
                request_id=request_id,
                hop=hop,
                usd_micro=usd_micro,
                daily_cap_micro=daily_cap_micro,
                req_cap_micro=req_cap_micro,
                now_ts=now_ts,
            )
        except (RedisError, TimeoutError, OSError):
            if usd_micro == 0:
                BUDGET_EVENTS.labels(outcome="zero_cost_allowed").inc()
                return True
            logger.warning(
                "Budget reserve failed closed due to Redis error tenant_id=%s request_id=%s hop=%d",
                tenant_id,
                request_id,
                hop,
            )
            BUDGET_EVENTS.labels(outcome="denied_redis_unavailable").inc()
            return False
        finally:
            GUARD_LATENCY_MS.labels(stage="reserve").observe((time.perf_counter() - t0) * 1000.0)

    async def _reserve_scope(
        self,
        *,
        keys: _ScopeKeys,
        enc_scope_id: str,
        register_in_tenants_z: bool,
        request_id: str,
        hop: int,
        usd_micro: int,
        daily_cap_micro: int,
        req_cap_micro: int,
        now_ts: float | None,
    ) -> bool:
        enc_req = encode_key_component(request_id)
        now = int(now_ts if now_ts is not None else time.time())
        day = format_utc_day(datetime.fromtimestamp(now, tz=UTC))
        item_key = f"{enc_req}:{hop}"
        orig_exp_ts = now + self._reservation_ttl_s
        assert self._redis is not None

        if register_in_tenants_z and usd_micro > 0:
            # Register BEFORE creating reservation to eliminate orphan-hold crash window.
            await self._redis_call(
                self._redis.zadd(
                    _TENANTS_ZSET_KEY, {enc_scope_id: now + TENANT_INDEX_TTL_S}, gt=True
                )
            )

        lua_keys = [
            keys.res(enc_req, hop),
            keys.settled(enc_req, hop),
            keys.held,
            keys.req_total(enc_req),
            keys.req_active(enc_req),
            keys.spend(day),
            keys.settled_log(day),
            keys.settled_agg_log(day),
            keys.res_exp,
            keys.epoch,
            keys.reconcile_cutoff,
            keys.reconcile_delta,
            keys.spend_rebuild_lock(day),
            keys.spend_live_buf(day),
            keys.spend_agg_live_buf(day),
            keys.held_suspect,
        ]
        res = await self._run_lua(
            "reserve",
            _LUA_RESERVE,
            lua_keys,
            [usd_micro, daily_cap_micro, req_cap_micro, day, item_key, orig_exp_ts],
        )
        ok = int(res[0]) == 1
        status = _decode_str(res[1])
        spent_micro = int(res[2])
        held_micro = int(res[3])

        if status == "CORRUPTED_STATE":
            CORRUPTED_STATE_TOTAL.labels(operation="reserve").inc()

        if ok:
            self._update_burn_metric(spent_micro, held_micro, daily_cap_micro)
            BUDGET_EVENTS.labels(outcome="reserved").inc()
            return True
        if usd_micro == 0 and status in (
            "SPEND_REBUILD_IN_PROGRESS",
            "SPEND_REBUILD_REQUIRED",
            "HELD_SUSPECT_FAIL_CLOSED",
        ):
            BUDGET_EVENTS.labels(outcome="zero_cost_allowed").inc()
            return True

        BUDGET_EVENTS.labels(outcome=f"denied_{status.lower()}").inc()
        return False

    async def settle(
        self,
        tenant_id: str,
        request_id: str,
        hop: int,
        actual_usd: float,
        *,
        limits: BudgetLimits | None = None,
        now_ts: float | None = None,
    ) -> SettlementOutcome:
        """Settle a hop reservation idempotently and update routed judge aggregate."""
        t0 = time.perf_counter()
        eff = limits or self._default_limits
        now = int(now_ts if now_ts is not None else time.time())
        cur_day = format_utc_day(datetime.fromtimestamp(now, tz=UTC))

        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            return SettlementOutcome(False, "INVALID_INPUT", 0.0, cur_day, 0.0)

        try:
            enc_tid = encode_key_component(tenant_id)
            keys = _ScopeKeys.for_tenant(tenant_id)
        except ValueError:
            return SettlementOutcome(False, "INVALID_INPUT", 0.0, cur_day, 0.0)

        # Clamp negative values to 0; non-finite values fail safely without crashing caller.
        actual_micro = _clamp_actual_micro(actual_usd)

        if self._redis is None:
            return SettlementOutcome(False, "REDIS_UNAVAILABLE", 0.0, cur_day, 0.0)

        try:
            outcome = await self._settle_scope(
                keys=keys,
                request_id=request_id,
                hop=hop,
                actual_micro=actual_micro,
                cur_day=cur_day,
                daily_cap_micro=usd_to_micro(eff.daily_budget_usd),
            )
            if outcome.ok and outcome.settled_actual_usd > 0.0:
                settled_micro = usd_to_micro(outcome.settled_actual_usd)
                enc_req = encode_key_component(request_id)
                global_item = f"{enc_tid}:{enc_req}:{hop}"
                try:
                    await self._record_routed_spend_for_judge(
                        global_item, settled_micro, outcome.day
                    )
                except (RedisError, TimeoutError, OSError):
                    logger.warning(
                        "Failed to sync judge routed spend tenant_id=%s request_id=%s hop=%d",
                        tenant_id,
                        request_id,
                        hop,
                    )
            return outcome
        except (RedisError, TimeoutError, OSError):
            logger.warning(
                "Budget settle encountered Redis error tenant_id=%s request_id=%s hop=%d",
                tenant_id,
                request_id,
                hop,
            )
            return SettlementOutcome(False, "REDIS_UNAVAILABLE", 0.0, cur_day, 0.0)
        finally:
            GUARD_LATENCY_MS.labels(stage="settle").observe((time.perf_counter() - t0) * 1000.0)

    async def _settle_scope(
        self,
        *,
        keys: _ScopeKeys,
        request_id: str,
        hop: int,
        actual_micro: int,
        cur_day: str,
        daily_cap_micro: int,
    ) -> SettlementOutcome:
        assert self._redis is not None
        enc_req = encode_key_component(request_id)
        item_key = f"{enc_req}:{hop}"
        adj_day = _day_minus_one(cur_day)

        res: Any = None
        for _attempt in range(3):
            # Peek target days from res / tombstone / settled_log / req_agg_applied for static KEYS.
            res_raw = await self._redis_call(self._redis.get(keys.res(enc_req, hop)))
            tomb_raw = (
                None
                if res_raw is not None
                else await self._redis_call(self._redis.get(keys.settled(enc_req, hop)))
            )
            agg_raw = await self._redis_call(self._redis.get(keys.req_agg_applied(enc_req)))

            res_day = cur_day
            if res_raw is not None:
                parts = _decode_str(res_raw).split(":")
                if len(parts) == 4 and len(parts[1]) == 8 and parts[1].isdigit():
                    res_day = parts[1]
            elif tomb_raw is not None:
                parts = _decode_str(tomb_raw).split(":")
                if len(parts) == 3 and len(parts[2]) == 8 and parts[2].isdigit():
                    res_day = parts[2]
            else:
                cur_log_raw = await self._redis_call(
                    self._redis.hget(keys.settled_log(cur_day), item_key)
                )
                if cur_log_raw is None:
                    adj_log_raw = await self._redis_call(
                        self._redis.hget(keys.settled_log(adj_day), item_key)
                    )
                    if adj_log_raw is not None:
                        res_day = adj_day

            agg_day = cur_day
            if agg_raw is not None:
                parts = _decode_str(agg_raw).split(":")
                if len(parts) == 2 and len(parts[1]) == 8 and parts[1].isdigit():
                    agg_day = parts[1]

            lua_keys = [
                keys.res(enc_req, hop),
                keys.settled(enc_req, hop),
                keys.held,
                keys.req_total(enc_req),
                keys.req_active(enc_req),
                keys.req_applied(enc_req),
                keys.req_agg_applied(enc_req),
                keys.res_exp,
                keys.epoch,
                keys.reconcile_cutoff,
                keys.reconcile_seen,
                keys.reconcile_delta,
                *self._day_bundle(keys, res_day),
                *self._day_bundle(keys, cur_day),
                *self._day_bundle(keys, adj_day),
                *self._day_bundle(keys, agg_day),
            ]
            res = await self._run_lua(
                "settle",
                _LUA_SETTLE,
                lua_keys,
                [actual_micro, str(hop), item_key, cur_day, enc_req, adj_day, agg_day, res_day],
            )
            if _decode_str(res[1]) != "RETRY_KEYS":
                break
        else:
            BUDGET_EVENTS.labels(outcome="retry_exhausted").inc()
            return SettlementOutcome(False, "RETRY_EXHAUSTED", 0.0, cur_day, 0.0)

        ok = int(res[0]) == 1
        status = _decode_str(res[1])
        overrun_micro = int(res[2])
        settled_day = _decode_str(res[3]) or cur_day
        settled_actual_micro = int(res[4])
        final_spend = int(res[5])
        final_held = int(res[6])

        if status == "CORRUPTED_STATE":
            CORRUPTED_STATE_TOTAL.labels(operation="settle").inc()
            return SettlementOutcome(False, status, 0.0, settled_day, 0.0)

        if overrun_micro > 0:
            BUDGET_OVERRUNS.inc()
            logger.warning(
                "Provider cost overrun request_id=%s hop=%d overrun_micro=%d",
                request_id,
                hop,
                overrun_micro,
            )
        if status == "FALLBACK_SETTLED":
            MISSING_RES_SETTLEMENTS.inc()
        if status == "CONFLICT_CORRECTED":
            BUDGET_DISCREPANCIES.labels(source="settle_vs_reconcile").inc()

        BUDGET_EVENTS.labels(outcome=status.lower()).inc()
        if ok:
            self._update_burn_metric(final_spend, final_held, daily_cap_micro)

        return SettlementOutcome(
            ok=ok,
            status=status,
            overrun_usd=micro_to_usd(overrun_micro),
            day=settled_day,
            settled_actual_usd=micro_to_usd(settled_actual_micro),
        )

    async def _record_routed_spend_for_judge(
        self, global_item_key: str, actual_micro: int, day: str
    ) -> None:
        if actual_micro <= 0:
            return
        jkeys = _ScopeKeys.for_judge()
        await self._run_lua(
            "record_routed_for_judge",
            _LUA_RECORD_ROUTED_FOR_JUDGE,
            [jkeys.routed_spend_total(day), jkeys.routed_spend_log(day)],
            [global_item_key, actual_micro],
        )

    async def reserve_judge(
        self,
        request_id: str,
        hop: int,
        usd: float,
        *,
        limits: BudgetLimits | None = None,
        now_ts: float | None = None,
    ) -> bool:
        """Reserve against isolated {j:judge_overhead} budget capped by judge_spend_cap_ratio."""
        if self._redis is None:
            return usd == 0.0
        try:
            usd_micro = usd_to_micro(usd)
        except ValueError:
            return False
        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            return False

        eff = limits or self._default_limits
        now = int(now_ts if now_ts is not None else time.time())
        day = format_utc_day(datetime.fromtimestamp(now, tz=UTC))
        jkeys = _ScopeKeys.for_judge()
        try:
            routed_raw = await self._redis_call(
                self._redis.get(jkeys.routed_spend_total(day))
            )
            routed_micro = 0 if routed_raw is None else int(_decode_str(routed_raw))
            ratio_cap = int(math.floor(routed_micro * eff.judge_spend_cap_ratio))
            floor_micro = usd_to_micro(eff.judge_bootstrap_floor_usd)
            max_cap_micro = usd_to_micro(eff.judge_max_daily_cap_usd)
            judge_daily_cap = min(max_cap_micro, max(floor_micro, ratio_cap))
            return await self._reserve_scope(
                keys=jkeys,
                enc_scope_id="judge_overhead",
                register_in_tenants_z=False,
                request_id=request_id,
                hop=hop,
                usd_micro=usd_micro,
                daily_cap_micro=judge_daily_cap,
                req_cap_micro=judge_daily_cap,
                now_ts=now_ts,
            )
        except (RedisError, TimeoutError, OSError, ValueError):
            return usd_micro == 0

    async def settle_judge(
        self,
        request_id: str,
        hop: int,
        actual_usd: float,
        *,
        limits: BudgetLimits | None = None,
        now_ts: float | None = None,
    ) -> SettlementOutcome:
        """Settle isolated {j:judge_overhead} hop reservation."""
        t0 = time.perf_counter()
        eff = limits or self._default_limits
        now = int(now_ts if now_ts is not None else time.time())
        cur_day = format_utc_day(datetime.fromtimestamp(now, tz=UTC))

        if isinstance(hop, bool) or not isinstance(hop, int) or hop < 1:
            return SettlementOutcome(False, "INVALID_INPUT", 0.0, cur_day, 0.0)
        try:
            encode_key_component(request_id)
            daily_cap_micro = usd_to_micro(eff.judge_max_daily_cap_usd)
        except ValueError:
            return SettlementOutcome(False, "INVALID_INPUT", 0.0, cur_day, 0.0)

        if self._redis is None:
            return SettlementOutcome(False, "REDIS_UNAVAILABLE", 0.0, cur_day, 0.0)

        actual_micro = _clamp_actual_micro(actual_usd)
        try:
            return await self._settle_scope(
                keys=_ScopeKeys.for_judge(),
                request_id=request_id,
                hop=hop,
                actual_micro=actual_micro,
                cur_day=cur_day,
                daily_cap_micro=daily_cap_micro,
            )
        except (RedisError, TimeoutError, OSError):
            logger.warning(
                "Judge settle encountered Redis error request_id=%s hop=%d",
                request_id,
                hop,
            )
            return SettlementOutcome(False, "REDIS_UNAVAILABLE", 0.0, cur_day, 0.0)
        finally:
            GUARD_LATENCY_MS.labels(stage="settle_judge").observe(
                (time.perf_counter() - t0) * 1000.0
            )

    async def reap_expired(
        self,
        *,
        now_ts: float | None = None,
        max_tenants_per_pass: int = 100,
        batch_per_tenant: int = 200,
    ) -> int:
        """Reap expired logical reservations across discovered tenants and prune idle tenants."""
        if self._redis is None:
            return 0
        now = int(now_ts if now_ts is not None else time.time())
        total_reaped = 0

        cursor = self._reap_tenant_cursor
        scanned_tenants = 0
        while scanned_tenants < max_tenants_per_pass:
            remaining = max(1, min(100, max_tenants_per_pass - scanned_tenants))
            cursor, batch = await self._redis_call(
                self._redis.zscan(_TENANTS_ZSET_KEY, cursor=cursor, count=remaining)
            )
            pairs = batch if isinstance(batch, list) else list(batch.items())
            for enc_tid_raw, score_raw in pairs:
                enc_tid = _decode_str(enc_tid_raw)
                scanned_tenants += 1
                try:
                    observed_score = float(score_raw)
                    tenant_id = urllib.parse.unquote(enc_tid)
                    keys = _ScopeKeys.for_tenant(tenant_id)
                    reaped = await self._reap_scope(keys, now=now, batch_size=batch_per_tenant)
                    total_reaped += reaped

                    zcard = int(await self._redis_call(self._redis.zcard(keys.res_exp)))
                    held_raw = await self._redis_call(self._redis.get(keys.held))
                    held_val = 0 if held_raw is None else int(_decode_str(held_raw))
                except ValueError:
                    CORRUPTED_STATE_TOTAL.labels(operation="reap").inc()
                    logger.warning(
                        "Corrupted tenant state during reap_expired; skipping enc_tid=%s",
                        enc_tid,
                    )
                    continue
                except (RedisError, TimeoutError, OSError):
                    logger.warning(
                        "Redis error during reap_expired for enc_tid=%s; continuing pass",
                        enc_tid,
                    )
                    continue

                if zcard > 0 or held_val > 0:
                    await self._redis_call(
                        self._redis.zadd(
                            _TENANTS_ZSET_KEY, {enc_tid: now + TENANT_INDEX_TTL_S}, gt=True
                        )
                    )
                elif observed_score <= now:
                    await self._run_lua(
                        "tenant_index_cleanup",
                        _LUA_TENANT_INDEX_CLEANUP,
                        [_TENANTS_ZSET_KEY],
                        [enc_tid, observed_score],
                    )
            if cursor == 0:
                break

        self._reap_tenant_cursor = cursor

        total_reaped += await self._reap_scope(
            _ScopeKeys.for_judge(), now=now, batch_size=batch_per_tenant
        )
        return total_reaped

    async def _reap_scope(self, keys: _ScopeKeys, *, now: int, batch_size: int) -> int:
        assert self._redis is not None
        expired = await self._redis_call(
            self._redis.zrangebyscore(keys.res_exp, "-inf", now, start=0, num=batch_size)
        )
        reaped = 0
        for raw_item in expired:
            item_key = _decode_str(raw_item)
            if ":" not in item_key:
                continue
            enc_req, _hop_s = item_key.rsplit(":", 1)
            lua_keys = [
                keys.res_from_item(item_key),
                keys.settled_from_item(item_key),
                keys.held,
                keys.req_total(enc_req),
                keys.req_active(enc_req),
                keys.req_applied(enc_req),
                keys.req_agg_applied(enc_req),
                keys.res_exp,
                keys.epoch,
                keys.reconcile_cutoff,
                keys.reconcile_seen,
                keys.reconcile_delta,
            ]
            res = await self._run_lua("reap_item", _LUA_REAP_ITEM, lua_keys, [item_key, now])
            if int(res[0]) == 1:
                reaped += 1
                BUDGET_EVENTS.labels(outcome="reaped").inc()
            elif _decode_str(res[1]) == "CORRUPTED_STATE":
                CORRUPTED_STATE_TOTAL.labels(operation="reap").inc()
        return reaped

    async def rebuild_spend_from_log(
        self,
        tenant_id: str,
        day: str,
        *,
        batch_size: int = 500,
        max_passes: int = 20,
        max_batch_stale_retries: int = 10,
        max_duration_s: float = 15.0,
        max_finalize_rounds: int = 10,
    ) -> int:
        """Bounded, lock-fenced spend reconstruction from settled_log + settled_agg_log."""
        if self._redis is None:
            raise BudgetRebuildError("Redis unavailable")
        keys = _ScopeKeys.for_tenant(tenant_id)
        uuid_tok = uuid.uuid4().hex
        init_res = await self._run_lua(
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
            [uuid_tok],
        )
        if int(init_res[0]) != 1:
            status = _decode_str(init_res[1])
            if status == "ALREADY_PRESENT":
                existing = await self._redis_call(self._redis.get(keys.spend(day)))
                return 0 if existing is None else int(_decode_str(existing))
            if status == "NO_LOG":
                return 0
            raise RebuildAbortedError(status)

        token_gen = _decode_str(init_res[2])
        lock_k = keys.spend_rebuild_lock(day)
        shadow_k = keys.spend_shadow(day)
        scans_k = keys.spend_scans_done(day)

        # Phase 1: Bounded full HSCAN of settled_log and settled_agg_log with fenced heartbeat
        phase1_deadline = time.monotonic() + max_duration_s
        last_heartbeat = time.monotonic()
        for log_k in (keys.settled_log(day), keys.settled_agg_log(day)):
            if await self._redis_call(self._redis.exists(log_k)):
                cursor = 0
                while True:
                    if time.monotonic() > phase1_deadline:
                        raise RebuildDrainTimeoutError(
                            f"Phase 1 scan timeout during spend rebuild for {day}"
                        )
                    cursor, raw_batch = await self._redis_call(
                        self._redis.hscan(log_k, cursor=cursor, count=batch_size)
                    )
                    if raw_batch:
                        costs = [_decode_str(v) for v in raw_batch.values()]
                        scan_res = await self._run_lua(
                            "rebuild_scan_batch",
                            _LUA_REBUILD_SCAN_BATCH,
                            [lock_k, shadow_k],
                            [token_gen, *costs],
                        )
                        if int(scan_res[0]) != 1:
                            raise RebuildAbortedError(_decode_str(scan_res[1]))
                        last_heartbeat = time.monotonic()
                    elif cursor != 0 or (time.monotonic() - last_heartbeat) >= 5.0:
                        hb_res = await self._run_lua(
                            "rebuild_heartbeat",
                            _LUA_REBUILD_HEARTBEAT,
                            [lock_k, shadow_k, scans_k],
                            [token_gen],
                        )
                        if int(hb_res[0]) != 1:
                            raise RebuildAbortedError(_decode_str(hb_res[1]))
                        last_heartbeat = time.monotonic()
                    if cursor == 0:
                        break

        mark_res = await self._run_lua(
            "rebuild_mark_scans_done",
            _LUA_REBUILD_MARK_SCANS_DONE,
            [
                keys.spend_rebuild_lock(day),
                keys.spend_scans_done(day),
                keys.spend_shadow(day),
            ],
            [token_gen],
        )
        if int(mark_res[0]) != 1:
            raise RebuildAbortedError(_decode_str(mark_res[1]))

        # Phase 2: Bounded multi-pass drain of both live buffers + atomic finalization
        for _ in range(max_finalize_rounds):
            await self._drain_live_buffer(
                buf_key=keys.spend_live_buf(day),
                merge_name="rebuild_merge_batch",
                merge_src=_LUA_REBUILD_MERGE_BATCH,
                merge_keys=[
                    keys.spend_rebuild_lock(day),
                    keys.spend_shadow(day),
                    keys.settled_log(day),
                    keys.spend_live_buf(day),
                    keys.spend_scans_done(day),
                ],
                token_gen=token_gen,
                batch_size=batch_size,
                max_passes=max_passes,
                max_batch_stale_retries=max_batch_stale_retries,
                max_duration_s=max_duration_s,
            )
            await self._drain_live_buffer(
                buf_key=keys.spend_agg_live_buf(day),
                merge_name="rebuild_merge_agg_batch",
                merge_src=_LUA_REBUILD_MERGE_AGG_BATCH,
                merge_keys=[
                    keys.spend_rebuild_lock(day),
                    keys.spend_shadow(day),
                    keys.settled_agg_log(day),
                    keys.spend_agg_live_buf(day),
                    keys.spend_scans_done(day),
                ],
                token_gen=token_gen,
                batch_size=batch_size,
                max_passes=max_passes,
                max_batch_stale_retries=max_batch_stale_retries,
                max_duration_s=max_duration_s,
            )
            fin_res = await self._run_lua(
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
                [token_gen],
            )
            if int(fin_res[0]) == 1:
                return int(fin_res[1])
            fin_err = _decode_str(fin_res[1])
            if fin_err == "MORE_LIVE_ITEMS":
                continue
            raise RebuildAbortedError(fin_err)

        raise RebuildDrainTimeoutError("Exceeded max_finalize_rounds during spend rebuild")

    async def _drain_live_buffer(
        self,
        *,
        buf_key: str,
        merge_name: str,
        merge_src: str,
        merge_keys: list[str],
        token_gen: str,
        batch_size: int,
        max_passes: int,
        max_batch_stale_retries: int,
        max_duration_s: float,
    ) -> int:
        assert self._redis is not None
        deadline = time.monotonic() + max_duration_s
        total_merged = 0
        for _ in range(max_passes):
            if int(await self._redis_call(self._redis.hlen(buf_key))) == 0:
                return total_merged

            cursor = 0
            merged_this_pass = 0
            while True:
                if time.monotonic() > deadline:
                    raise RebuildDrainTimeoutError(f"Drain timeout on {buf_key}")
                cursor, raw_batch = await self._redis_call(
                    self._redis.hscan(buf_key, cursor=cursor, count=batch_size)
                )
                if not raw_batch:
                    if cursor == 0:
                        break
                    hb_res = await self._run_lua(
                        "rebuild_heartbeat",
                        _LUA_REBUILD_HEARTBEAT,
                        [merge_keys[0], merge_keys[1], merge_keys[4]],
                        [token_gen],
                    )
                    if int(hb_res[0]) != 1:
                        raise RebuildAbortedError(_decode_str(hb_res[1]))
                    continue

                items = [
                    (_decode_str(k), _decode_str(v))
                    for k, v in raw_batch.items()
                ]
                merged_this_pass += await self._merge_batch_with_cas_retry(
                    buf_key=buf_key,
                    merge_name=merge_name,
                    merge_src=merge_src,
                    merge_keys=merge_keys,
                    token_gen=token_gen,
                    batch_items=items,
                    deadline=deadline,
                    max_batch_stale_retries=max_batch_stale_retries,
                )
                if cursor == 0:
                    break

            total_merged += merged_this_pass
            if int(await self._redis_call(self._redis.hlen(buf_key))) == 0:
                return total_merged
            if merged_this_pass == 0:
                raise RebuildNoProgressError(f"Zero progress on full HSCAN pass of {buf_key}")

        raise RebuildDrainTimeoutError(f"Exceeded max_passes={max_passes} draining {buf_key}")

    async def _merge_batch_with_cas_retry(
        self,
        *,
        buf_key: str,
        merge_name: str,
        merge_src: str,
        merge_keys: list[str],
        token_gen: str,
        batch_items: list[tuple[str, str]],
        deadline: float,
        max_batch_stale_retries: int,
    ) -> int:
        assert self._redis is not None
        current_items = batch_items
        for attempt in range(max_batch_stale_retries + 1):
            if time.monotonic() > deadline:
                raise RebuildDrainTimeoutError(f"Batch retry timeout on {buf_key}")
            if not current_items:
                return 0
            flat_args: list[str] = [token_gen]
            for k_s, v_s in current_items:
                flat_args.extend((k_s, v_s))

            res = await self._run_lua(merge_name, merge_src, merge_keys, flat_args)
            if int(res[0]) == 1:
                return len(current_items)
            status = _decode_str(res[1])
            if status == "STALE_BATCH":
                if attempt >= max_batch_stale_retries:
                    raise RebuildContentionError(f"Exceeded stale retries on {buf_key}")
                await asyncio.sleep(random.uniform(0.001, 0.004))
                keys_only = [k for k, _ in current_items]
                fresh_vals = await self._redis_call(self._redis.hmget(buf_key, keys_only))
                refreshed: list[tuple[str, str]] = []
                for k_s, v_raw in zip(keys_only, fresh_vals, strict=True):
                    if v_raw is not None:
                        refreshed.append((k_s, _decode_str(v_raw)))
                current_items = refreshed
                continue
            raise RebuildAbortedError(status)
        return 0

    async def _verify_cluster_slot_stable(
        self, sample_key: str, expected_node: Any | None = None
    ) -> tuple[bool, Any | None, str]:
        """Verify Redis Cluster slot ownership and check for active migration/importing."""
        assert self._redis is not None
        get_node = getattr(self._redis, "get_node_from_key", None)
        if get_node is None:
            return True, None, "ok"

        try:
            node = get_node(sample_key)
            if node is None:
                return False, None, "topology_unavailable"
            if expected_node is not None and node != expected_node:
                return False, node, "slot_migration"
            cluster_nodes = getattr(self._redis, "cluster_nodes", None)
            if callable(cluster_nodes):
                nodes_info = await self._redis_call(cluster_nodes())
                if isinstance(nodes_info, dict):
                    for info in nodes_info.values():
                        if isinstance(info, dict):
                            slots = info.get("slots", ())
                            if any(
                                isinstance(s, str) and ("->-" in s or "-<-" in s)
                                for s in slots
                            ):
                                return False, node, "slot_migrating"
            return True, node, "ok"
        except (MovedError, AskError, TryAgainError, ClusterDownError, RedisError, TimeoutError):
            return False, None, "topology_error"

    async def reconcile_held(
        self,
        tenant_id: str,
        *,
        batch_size: int = 200,
        fail_closed_on_abort: bool = False,
    ) -> int | None:
        """Bounded CAS reconciliation of held:{t} and repair of missing res_exp entries."""
        if self._redis is None:
            return None
        keys = _ScopeKeys.for_tenant(tenant_id)
        stable, start_node, reason = await self._verify_cluster_slot_stable(keys.res_exp)
        if not stable:
            await self._handle_held_abort(keys, reason, fail_closed_on_abort)
            return None

        token = uuid.uuid4().hex
        lock_acquired = False
        try:
            init_res = await self._run_lua(
                "reconcile_held_init",
                _LUA_RECONCILE_HELD_INIT,
                [
                    keys.epoch,
                    keys.reconcile_lock,
                    keys.reconcile_cutoff,
                    keys.reconcile_shadow,
                    keys.reconcile_delta,
                    keys.reconcile_seen,
                ],
                [token],
            )
            if int(init_res[0]) != 1:
                await self._handle_held_abort(keys, "locked", fail_closed_on_abort)
                return None
            lock_acquired = True

            scan_kwargs: dict[str, Any] = {"match": f"{keys.res_prefix}*", "count": batch_size}
            if start_node is not None:
                scan_kwargs["target_nodes"] = start_node

            # 1. Bounded SCAN of active res:{t}:* keys
            cursor = 0
            while True:
                cursor, batch_keys = await self._redis_call(
                    self._redis.scan(cursor=cursor, **scan_kwargs)
                )
                if batch_keys:
                    res_key_strs = [_decode_str(k) for k in batch_keys]
                    item_keys = [rk[len(keys.res_prefix) :] for rk in res_key_strs]
                    s_res = await self._run_lua(
                        "reconcile_held_scan_batch",
                        _LUA_RECONCILE_HELD_SCAN_BATCH,
                        [
                            keys.reconcile_lock,
                            keys.reconcile_cutoff,
                            keys.reconcile_shadow,
                            keys.reconcile_seen,
                            keys.res_exp,
                            *res_key_strs,
                        ],
                        [token, *item_keys],
                    )
                    if int(s_res[0]) != 1:
                        await self._handle_held_abort(
                            keys,
                            _decode_str(s_res[1]).lower(),
                            fail_closed_on_abort,
                            token=token,
                        )
                        return None
                if cursor == 0:
                    break

            # 2. Bounded ZSCAN pruning orphan res_exp entries
            zcursor = 0
            zscan_kwargs: dict[str, Any] = {"count": batch_size}
            if start_node is not None:
                zscan_kwargs["target_nodes"] = start_node
            while True:
                zcursor, zbatch = await self._redis_call(
                    self._redis.zscan(keys.res_exp, cursor=zcursor, **zscan_kwargs)
                )
                members = (
                    [_decode_str(m) for m, _ in zbatch]
                    if isinstance(zbatch, list)
                    else [_decode_str(m) for m in zbatch.keys()]
                )
                if members:
                    p_res = await self._run_lua(
                        "reconcile_held_prune_batch",
                        _LUA_RECONCILE_HELD_PRUNE_BATCH,
                        [
                            keys.reconcile_lock,
                            keys.res_exp,
                            *(keys.res_from_item(m) for m in members),
                        ],
                        [token, *members],
                    )
                    if int(p_res[0]) != 1:
                        await self._handle_held_abort(
                            keys,
                            _decode_str(p_res[1]).lower(),
                            fail_closed_on_abort,
                            token=token,
                        )
                        return None
                if zcursor == 0:
                    break

            # 3. Re-verify Cluster topology stability before finishing
            still_stable, _, post_reason = await self._verify_cluster_slot_stable(
                keys.res_exp, expected_node=start_node
            )
            if not still_stable:
                await self._handle_held_abort(
                    keys, post_reason, fail_closed_on_abort, token=token
                )
                return None

            fin_res = await self._run_lua(
                "reconcile_held_finish",
                _LUA_RECONCILE_HELD_FINISH,
                [
                    keys.reconcile_lock,
                    keys.reconcile_cutoff,
                    keys.reconcile_shadow,
                    keys.reconcile_delta,
                    keys.reconcile_seen,
                    keys.held,
                    keys.epoch,
                    keys.held_suspect,
                ],
                [token],
            )
            if int(fin_res[0]) != 1:
                await self._handle_held_abort(
                    keys,
                    _decode_str(fin_res[1]).lower(),
                    fail_closed_on_abort,
                    token=token,
                )
                return None
            return int(fin_res[1])
        except (MovedError, AskError, TryAgainError, ClusterDownError, RedisError, TimeoutError):
            await self._handle_held_abort(
                keys,
                "slot_migration_or_error",
                fail_closed_on_abort,
                token=token if lock_acquired else None,
            )
            return None

    async def _handle_held_abort(
        self,
        keys: _ScopeKeys,
        reason: str,
        fail_closed_on_abort: bool,
        *,
        token: str | None = None,
    ) -> None:
        HELD_RECONCILE_ABORTED.labels(reason=reason).inc()
        if self._redis is None:
            return
        if token is not None:
            try:
                await self._run_lua(
                    "reconcile_held_abort",
                    _LUA_RECONCILE_HELD_ABORT,
                    [
                        keys.reconcile_lock,
                        keys.reconcile_cutoff,
                        keys.reconcile_shadow,
                        keys.reconcile_delta,
                        keys.reconcile_seen,
                    ],
                    [token],
                )
            except (RedisError, TimeoutError, OSError):
                pass
        if fail_closed_on_abort:
            try:
                # Persistent marker (no TTL): blocks paid reserve() until clean reconcile finishes.
                await self._redis_call(self._redis.set(keys.held_suspect, "1"))
            except (RedisError, TimeoutError, OSError):
                pass

    async def reconcile_from_db(
        self,
        session: AsyncSession,
        *,
        lookback_days: int = DEFAULT_RETENTION_DAYS,
        now_dt: datetime | None = None,
    ) -> dict[str, int]:
        """Idempotently recover both daily and request-level ledgers from PostgreSQL."""
        if self._redis is None:
            return {"added_micro": 0, "discrepancies": 0}
        now = now_dt or datetime.now(UTC)
        cutoff_dt = now - timedelta(days=lookback_days)

        # 1. Per-hop ModelCallRecord rows joined with RequestRecord.tenant_id
        hop_stmt = (
            select(
                RequestRecord.tenant_id,
                ModelCallRecord.request_id,
                ModelCallRecord.hop,
                ModelCallRecord.cost_usd,
                ModelCallRecord.started_at,
            )
            .join(RequestRecord, RequestRecord.id == ModelCallRecord.request_id)
            .where(RequestRecord.tenant_id.is_not(None))
            .where(ModelCallRecord.started_at >= cutoff_dt)
            .where(ModelCallRecord.cost_usd.is_not(None))
        )
        hop_rows = (await session.execute(hop_stmt)).all()

        # 2. RequestRecord rows for aggregate-only convergence against latest PG request cost
        req_stmt = (
            select(
                RequestRecord.id,
                RequestRecord.tenant_id,
                RequestRecord.cost_usd,
                RequestRecord.created_at,
            )
            .where(RequestRecord.tenant_id.is_not(None))
            .where(RequestRecord.created_at >= cutoff_dt)
        )
        req_rows = (await session.execute(req_stmt)).all()

        total_added = 0
        total_discrepancies = 0

        for tenant_id, request_id, hop, cost_usd, started_at in hop_rows:
            if not tenant_id:
                continue
            day = format_utc_day(started_at)
            pg_micro = usd_to_micro(float(cost_usd or 0.0))
            enc_tid = encode_key_component(tenant_id)
            enc_req = encode_key_component(request_id)
            item_key = f"{enc_req}:{hop}"
            keys = _ScopeKeys.for_tenant(tenant_id)

            res = await self._run_lua(
                "reconcile_db_hop",
                _LUA_RECONCILE_DB_HOP,
                [
                    keys.spend(day),
                    keys.settled_log(day),
                    keys.settled_agg_log(day),
                    keys.req_total(enc_req),
                    keys.req_active(enc_req),
                    keys.req_applied(enc_req),
                    keys.res(enc_req, int(hop)),
                    keys.settled(enc_req, int(hop)),
                    keys.spend_rebuild_lock(day),
                    keys.spend_live_buf(day),
                    keys.spend_agg_live_buf(day),
                ],
                [item_key, str(int(hop)), pg_micro, day],
            )
            if int(res[0]) == 1:
                total_added += int(res[1])
                disc = int(res[2])
                if disc > 0:
                    total_discrepancies += disc
                    BUDGET_DISCREPANCIES.labels(source="postgres_reconcile").inc(disc)
                if pg_micro > 0:
                    await self._record_routed_spend_for_judge(
                        f"{enc_tid}:{enc_req}:{int(hop)}", pg_micro, day
                    )

        for request_id, tenant_id, cost_usd, created_at in req_rows:
            if not tenant_id:
                continue
            req_day = format_utc_day(created_at)
            pg_req_micro = usd_to_micro(float(cost_usd or 0.0))
            enc_req = encode_key_component(request_id)
            keys = _ScopeKeys.for_tenant(tenant_id)

            agg_raw = await self._redis_call(self._redis.get(keys.req_agg_applied(enc_req)))
            agg_day = req_day
            if agg_raw is not None:
                parts = _decode_str(agg_raw).split(":")
                if len(parts) == 2 and len(parts[1]) == 8 and parts[1].isdigit():
                    agg_day = parts[1]

            agg_res = await self._run_lua(
                "reconcile_db_agg",
                _LUA_RECONCILE_DB_AGG,
                [
                    keys.req_total(enc_req),
                    keys.req_active(enc_req),
                    keys.req_applied(enc_req),
                    keys.req_agg_applied(enc_req),
                    keys.spend(req_day),
                    keys.settled_agg_log(req_day),
                    keys.spend(agg_day),
                    keys.settled_agg_log(agg_day),
                    keys.settled_log(req_day),
                    keys.spend_rebuild_lock(req_day),
                    keys.spend_live_buf(req_day),
                    keys.spend_agg_live_buf(req_day),
                    keys.spend_rebuild_lock(agg_day),
                    keys.spend_live_buf(agg_day),
                    keys.spend_agg_live_buf(agg_day),
                    keys.settled_log(agg_day),
                ],
                [enc_req, pg_req_micro, req_day],
            )
            if int(agg_res[0]) == 1:
                delta = int(agg_res[1])
                total_added += delta

        return {"added_micro": total_added, "discrepancies": total_discrepancies}


__all__ = [
    "BUDGET_BURN_RATIO",
    "BUDGET_DISCREPANCIES",
    "BUDGET_EVENTS",
    "BUDGET_OVERRUNS",
    "BudgetLimits",
    "BudgetRebuildError",
    "CORRUPTED_STATE_TOTAL",
    "HELD_RECONCILE_ABORTED",
    "MAX_MICRO_USD",
    "MICRO_USD_PER_USD",
    "MISSING_RES_SETTLEMENTS",
    "RebuildAbortedError",
    "RebuildContentionError",
    "RebuildDrainTimeoutError",
    "RebuildNoProgressError",
    "RedisBudgetGuard",
    "SettlementOutcome",
    "encode_key_component",
    "format_utc_day",
    "micro_to_usd",
    "usd_to_micro",
]
