"""Exact SHA-256 prompt cache with Redis backend, in-memory fallback, and tenant isolation."""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from typing import Any

from prometheus_client import Counter
from pydantic import BaseModel

from routellm.analyzer.preprocessing import normalize_text
from routellm.contracts.models import PrivacyClass

EXACT_CACHE_EVENTS = Counter(
    "routellm_cache_exact_events_total",
    "Exact cache lookup/store outcomes",
    ["outcome"],
)


class ExactCacheEntry(BaseModel):
    """Safely serializable exact cache record (never stores raw PII)."""

    version: str
    tenant_id: str
    prompt_sha256: str
    prompt_preview: str
    response_text: str
    intent: str
    task_class: str
    model_id: str
    context_hash: str
    created_at: float
    expires_at: float


def compute_context_hash(system_context: str | None = None, extra: str | None = None) -> str:
    """Compute stable hash of conversation/system context for cache compatibility."""
    joined = f"{normalize_text(system_context or '')}||{normalize_text(extra or '')}"
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]


def compute_exact_key_hash(prompt: str, context_hash: str = "") -> str:
    """Compute SHA-256 over normalized prompt text and context compatibility hash."""
    norm = normalize_text(prompt).lower()
    payload = f"{norm}||{context_hash}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ExactCache:
    """Tenant-isolated exact SHA-256 prompt cache with Redis + in-memory TTL fallback."""

    def __init__(
        self,
        redis_client: Any | None = None,
        ttl_s: int = 3600,
        version: str = "v1",
        max_memory_entries: int = 1024,
    ) -> None:
        self._redis = redis_client
        self._ttl_s = ttl_s
        self._version = version
        self._max_memory_entries = max_memory_entries
        self._memory: OrderedDict[str, ExactCacheEntry] = OrderedDict()
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._evictions = 0
        self._redis_errors = 0

    def _redis_key(self, tenant_id: str, prompt_hash: str) -> str:
        return f"cache:exact:{tenant_id}:{self._version}:{prompt_hash}"

    def _purge_expired_memory(self, now: float | None = None) -> None:
        ts = now if now is not None else time.time()
        expired = [k for k, v in self._memory.items() if v.expires_at <= ts]
        for k in expired:
            self._memory.pop(k, None)
            self._evictions += 1

    async def get(
        self,
        tenant_id: str,
        prompt: str,
        privacy: PrivacyClass,
        context_hash: str = "",
    ) -> ExactCacheEntry | None:
        """Look up an exact cached response; only PUBLIC prompts are eligible."""
        if privacy != PrivacyClass.PUBLIC:
            self._misses += 1
            EXACT_CACHE_EVENTS.labels(outcome="privacy_skip").inc()
            return None

        prompt_hash = compute_exact_key_hash(prompt, context_hash)
        key = self._redis_key(tenant_id, prompt_hash)

        if self._redis is not None:
            try:
                raw = await self._redis.get(key)
                if raw is not None:
                    raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    entry = ExactCacheEntry.model_validate_json(raw_str)
                    if (
                        entry.tenant_id == tenant_id
                        and entry.version == self._version
                        and entry.context_hash == context_hash
                        and entry.expires_at > time.time()
                    ):
                        self._hits += 1
                        EXACT_CACHE_EVENTS.labels(outcome="hit").inc()
                        return entry
            except Exception:
                self._redis_errors += 1

        self._purge_expired_memory()
        entry_mem = self._memory.get(key)
        if entry_mem is not None:
            if (
                entry_mem.tenant_id == tenant_id
                and entry_mem.version == self._version
                and entry_mem.context_hash == context_hash
                and entry_mem.expires_at > time.time()
            ):
                self._memory.move_to_end(key)
                self._hits += 1
                EXACT_CACHE_EVENTS.labels(outcome="hit").inc()
                return entry_mem
            self._memory.pop(key, None)

        self._misses += 1
        EXACT_CACHE_EVENTS.labels(outcome="miss").inc()
        return None

    async def set(
        self,
        tenant_id: str,
        prompt: str,
        response_text: str,
        privacy: PrivacyClass,
        intent: str,
        task_class: str,
        model_id: str,
        context_hash: str = "",
        pii_detected: bool = False,
        ttl_s: int | None = None,
    ) -> bool:
        """Store a response in exact cache if PUBLIC and free of PII."""
        if privacy != PrivacyClass.PUBLIC or pii_detected:
            return False

        now = time.time()
        ttl = ttl_s if ttl_s is not None else self._ttl_s
        prompt_hash = compute_exact_key_hash(prompt, context_hash)
        key = self._redis_key(tenant_id, prompt_hash)
        entry = ExactCacheEntry(
            version=self._version,
            tenant_id=tenant_id,
            prompt_sha256=prompt_hash,
            prompt_preview=normalize_text(prompt)[:120],
            response_text=response_text,
            intent=intent,
            task_class=task_class,
            model_id=model_id,
            context_hash=context_hash,
            created_at=now,
            expires_at=now + ttl,
        )

        if self._redis is not None:
            try:
                await self._redis.set(key, entry.model_dump_json(), ex=ttl)
            except Exception:
                self._redis_errors += 1

        self._purge_expired_memory(now)
        self._memory[key] = entry
        self._memory.move_to_end(key)
        while len(self._memory) > self._max_memory_entries:
            self._memory.popitem(last=False)
            self._evictions += 1

        self._stores += 1
        EXACT_CACHE_EVENTS.labels(outcome="store").inc()
        return True

    async def clear(self, tenant_id: str | None = None) -> int:
        """Clear entries for a specific tenant or all tenants."""
        removed = 0
        if tenant_id is None:
            removed = len(self._memory)
            self._memory.clear()
        else:
            prefix = f"cache:exact:{tenant_id}:"
            keys = [k for k in self._memory if k.startswith(prefix)]
            for k in keys:
                self._memory.pop(k, None)
            removed = len(keys)

        if self._redis is not None:
            try:
                pattern = (
                    f"cache:exact:{tenant_id}:*" if tenant_id else "cache:exact:*"
                )
                redis_keys = [k async for k in self._redis.scan_iter(match=pattern)]
                if redis_keys:
                    await self._redis.delete(*redis_keys)
                    removed = max(removed, len(redis_keys))
            except Exception:
                self._redis_errors += 1
        return removed

    def stats(self) -> dict[str, Any]:
        self._purge_expired_memory()
        total_lookups = self._hits + self._misses
        return {
            "backend": "redis+memory" if self._redis is not None else "memory",
            "version": self._version,
            "entries": len(self._memory),
            "hits": self._hits,
            "misses": self._misses,
            "hit_rate": round(self._hits / total_lookups, 4) if total_lookups else 0.0,
            "stores": self._stores,
            "evictions": self._evictions,
            "redis_errors": self._redis_errors,
        }
