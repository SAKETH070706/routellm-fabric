"""Semantic memory cache using embeddings, cosine similarity, and compatibility guards.

Enforces Section 4.3 Step 5, Section 7.4, Section 8.2, and Threat T10:
- Per-tenant isolation (never returns another tenant's entry).
- PUBLIC prompts only (never caches or serves PII/SENSITIVE/INTERNAL/RESTRICTED).
- Excludes math, code, extract (per policies.yaml), personalized requests,
  time-sensitive queries, incompatible contexts, and unvalidated tool outputs.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from prometheus_client import Counter
from pydantic import BaseModel

from routellm.analyzer.preprocessing import normalize_text
from routellm.cache.embeddings import EmbeddingBackend, cosine_similarity
from routellm.contracts.models import PrivacyClass

SEMANTIC_CACHE_EVENTS = Counter(
    "routellm_cache_semantic_events_total",
    "Semantic cache lookup/store outcomes",
    ["outcome"],
)

_PERSONALIZED_RE = re.compile(
    r"\b(my|mine|i am|i'm|i have|i've|for me|for my|our company|our account|my name)\b",
    re.IGNORECASE,
)
_TIME_SENSITIVE_RE = re.compile(
    r"\b(today|right now|currently|latest|breaking|stock price|weather|"
    r"live score|this week|yesterday|tomorrow|current time|what time is it)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CacheEligibility:
    eligible: bool
    reason: str


class SemanticCacheEntry(BaseModel):
    """Serializable semantic cache entry stored in Redis hash/JSON and memory."""

    key: str
    version: str
    tenant_id: str
    prompt_preview: str
    embedding: list[float]
    response_text: str
    intent: str
    task_class: str
    model_id: str
    context_hash: str
    profile: str
    quality_score: float = 1.0
    created_at: float
    expires_at: float


class SemanticCacheHit(BaseModel):
    """Matched semantic cache entry with similarity score."""

    entry: SemanticCacheEntry
    similarity: float


def check_cache_eligibility(
    prompt: str,
    privacy: PrivacyClass,
    task_class: str,
    exclude_task_classes: list[str],
    pii_detected: bool = False,
    flagged: bool = False,
    tool_failed_or_unvalidated: bool = False,
) -> CacheEligibility:
    """Verify whether a prompt/response pair is safe and valid for semantic caching."""
    if privacy != PrivacyClass.PUBLIC or pii_detected:
        return CacheEligibility(False, f"privacy_class={privacy.value}")
    if flagged:
        return CacheEligibility(False, "security_flagged")
    if task_class in exclude_task_classes:
        return CacheEligibility(False, f"excluded_task_class={task_class}")
    if tool_failed_or_unvalidated:
        return CacheEligibility(False, "unvalidated_tool_output")
    if _PERSONALIZED_RE.search(prompt):
        return CacheEligibility(False, "personalized_prompt")
    if _TIME_SENSITIVE_RE.search(prompt):
        return CacheEligibility(False, "time_sensitive_prompt")
    return CacheEligibility(True, "eligible")


class SemanticCache:
    """Tenant-isolated semantic prompt cache with Redis + in-memory fallback."""

    def __init__(
        self,
        embedding_backend: EmbeddingBackend | None = None,
        redis_client: Any | None = None,
        threshold: float = 0.90,
        ttl_s: int = 3600,
        version: str = "v1",
        exclude_task_classes: list[str] | None = None,
        max_memory_entries: int = 1024,
    ) -> None:
        self._embedder = embedding_backend or EmbeddingBackend()
        self._redis = redis_client
        self._threshold = threshold
        self._ttl_s = ttl_s
        self._version = version
        self._exclude_task_classes = exclude_task_classes or ["math", "code", "extract"]
        self._max_memory_entries = max_memory_entries
        self._memory: dict[str, OrderedDict[str, SemanticCacheEntry]] = {}
        self._hits = 0
        self._misses = 0
        self._stores = 0
        self._skips = 0
        self._evictions = 0
        self._redis_errors = 0

    def _entry_key(self, tenant_id: str, prompt: str, context_hash: str) -> str:
        norm = normalize_text(prompt).lower()
        digest = hashlib.sha256(f"{norm}||{context_hash}".encode()).hexdigest()[:24]
        return f"cache:{tenant_id}:{digest}"

    def _purge_expired(self, tenant_id: str, now: float | None = None) -> None:
        ts = now if now is not None else time.time()
        bucket = self._memory.get(tenant_id)
        if not bucket:
            return
        expired = [k for k, v in bucket.items() if v.expires_at <= ts]
        for k in expired:
            bucket.pop(k, None)
            self._evictions += 1

    async def _load_tenant_entries(self, tenant_id: str) -> list[SemanticCacheEntry]:
        now = time.time()
        self._purge_expired(tenant_id, now)
        entries_map: dict[str, SemanticCacheEntry] = dict(self._memory.get(tenant_id, {}))

        if self._redis is not None:
            try:
                pattern = f"cache:{tenant_id}:*"
                async for raw_key in self._redis.scan_iter(match=pattern):
                    key_str = (
                        raw_key.decode("utf-8") if isinstance(raw_key, bytes) else str(raw_key)
                    )
                    if key_str.startswith("cache:exact:") or key_str.startswith("cache:idx:"):
                        continue
                    data = await self._redis.hgetall(key_str)
                    if not data:
                        continue
                    payload_raw = data.get("payload") or data.get(b"payload")
                    if not payload_raw:
                        continue
                    payload_str = (
                        payload_raw.decode("utf-8")
                        if isinstance(payload_raw, bytes)
                        else str(payload_raw)
                    )
                    entry = SemanticCacheEntry.model_validate_json(payload_str)
                    if (
                        entry.tenant_id == tenant_id
                        and entry.version == self._version
                        and entry.expires_at > now
                    ):
                        entries_map[entry.key] = entry
            except Exception:
                self._redis_errors += 1

        return [
            e
            for e in entries_map.values()
            if e.tenant_id == tenant_id and e.version == self._version and e.expires_at > now
        ]

    async def search(
        self,
        tenant_id: str,
        prompt: str,
        privacy: PrivacyClass = PrivacyClass.PUBLIC,
        task_class: str = "qa_simple",
        context_hash: str = "",
        threshold: float | None = None,
        top_k: int = 5,
        pii_detected: bool = False,
        record_stats: bool = False,
    ) -> list[SemanticCacheHit]:
        """Search tenant-scoped semantic entries above similarity threshold."""
        elig = check_cache_eligibility(
            prompt=prompt,
            privacy=privacy,
            task_class=task_class,
            exclude_task_classes=self._exclude_task_classes,
            pii_detected=pii_detected,
        )
        if not elig.eligible:
            if record_stats:
                self._skips += 1
                SEMANTIC_CACHE_EVENTS.labels(outcome="skip").inc()
            return []

        thresh = threshold if threshold is not None else self._threshold
        query_emb = await self._embedder.embed(prompt)
        entries = await self._load_tenant_entries(tenant_id)

        hits: list[SemanticCacheHit] = []
        for entry in entries:
            if entry.context_hash != context_hash:
                continue
            if entry.quality_score < 0.5:
                continue
            sim = cosine_similarity(query_emb, entry.embedding)
            if sim >= thresh:
                hits.append(SemanticCacheHit(entry=entry, similarity=round(sim, 4)))

        hits.sort(key=lambda h: h.similarity, reverse=True)
        if record_stats:
            if hits:
                self._hits += 1
                SEMANTIC_CACHE_EVENTS.labels(outcome="hit").inc()
            else:
                self._misses += 1
                SEMANTIC_CACHE_EVENTS.labels(outcome="miss").inc()
        return hits[:top_k]

    async def lookup(
        self,
        tenant_id: str,
        prompt: str,
        privacy: PrivacyClass,
        task_class: str,
        context_hash: str = "",
        threshold: float | None = None,
        pii_detected: bool = False,
    ) -> SemanticCacheHit | None:
        """Lookup single best semantic cache hit with hit/miss tracking."""
        hits = await self.search(
            tenant_id=tenant_id,
            prompt=prompt,
            privacy=privacy,
            task_class=task_class,
            context_hash=context_hash,
            threshold=threshold,
            top_k=1,
            pii_detected=pii_detected,
            record_stats=True,
        )
        return hits[0] if hits else None

    async def store(
        self,
        tenant_id: str,
        prompt: str,
        response_text: str,
        privacy: PrivacyClass,
        intent: str,
        task_class: str,
        model_id: str,
        context_hash: str = "",
        profile: str = "balanced",
        pii_detected: bool = False,
        flagged: bool = False,
        tool_failed_or_unvalidated: bool = False,
        ttl_s: int | None = None,
    ) -> CacheEligibility:
        """Store response in semantic cache only if all compatibility checks pass."""
        elig = check_cache_eligibility(
            prompt=prompt,
            privacy=privacy,
            task_class=task_class,
            exclude_task_classes=self._exclude_task_classes,
            pii_detected=pii_detected,
            flagged=flagged,
            tool_failed_or_unvalidated=tool_failed_or_unvalidated,
        )
        if not elig.eligible:
            return elig

        now = time.time()
        ttl = ttl_s if ttl_s is not None else self._ttl_s
        emb = await self._embedder.embed(prompt)
        key = self._entry_key(tenant_id, prompt, context_hash)
        entry = SemanticCacheEntry(
            key=key,
            version=self._version,
            tenant_id=tenant_id,
            prompt_preview=normalize_text(prompt)[:120],
            embedding=emb,
            response_text=response_text,
            intent=intent,
            task_class=task_class,
            model_id=model_id,
            context_hash=context_hash,
            profile=profile,
            quality_score=1.0,
            created_at=now,
            expires_at=now + ttl,
        )

        if self._redis is not None:
            try:
                await self._redis.hset(
                    key,
                    mapping={
                        "payload": entry.model_dump_json(),
                        "answer": response_text,
                        "ts": str(now),
                    },
                )
                await self._redis.expire(key, ttl)
            except Exception:
                self._redis_errors += 1

        bucket = self._memory.setdefault(tenant_id, OrderedDict())
        self._purge_expired(tenant_id, now)
        bucket[key] = entry
        bucket.move_to_end(key)
        while len(bucket) > self._max_memory_entries:
            bucket.popitem(last=False)
            self._evictions += 1

        self._stores += 1
        SEMANTIC_CACHE_EVENTS.labels(outcome="store").inc()
        return elig

    async def apply_quality_feedback(
        self, tenant_id: str, key: str, accepted: bool, score: float
    ) -> bool:
        """Allow M4 evaluation/feedback to demote or invalidate low-quality cached entries."""
        bucket = self._memory.get(tenant_id)
        if bucket and key in bucket:
            entry = bucket[key]
            if not accepted or score < 0.5:
                bucket.pop(key, None)
                return True
            bucket[key] = entry.model_copy(update={"quality_score": score})
            return True
        return False

    async def clear(self, tenant_id: str | None = None) -> int:
        """Clear semantic cache entries for one tenant or all tenants."""
        removed = 0
        if tenant_id is None:
            removed = sum(len(b) for b in self._memory.values())
            self._memory.clear()
        else:
            bucket = self._memory.pop(tenant_id, None)
            removed = len(bucket) if bucket else 0

        if self._redis is not None:
            try:
                pattern = f"cache:{tenant_id}:*" if tenant_id else "cache:*"
                keys = [
                    k
                    async for k in self._redis.scan_iter(match=pattern)
                    if not (
                        (k.decode("utf-8") if isinstance(k, bytes) else str(k)).startswith(
                            "cache:exact:"
                        )
                    )
                ]
                if keys:
                    await self._redis.delete(*keys)
                    removed = max(removed, len(keys))
            except Exception:
                self._redis_errors += 1
        return removed

    def stats(self) -> dict[str, Any]:
        for tid in list(self._memory.keys()):
            self._purge_expired(tid)
        total_entries = sum(len(b) for b in self._memory.values())
        lookups = self._hits + self._misses
        return {
            "backend": "redis+memory" if self._redis is not None else "memory",
            "embedding_backend": self._embedder.backend_name,
            "threshold": self._threshold,
            "version": self._version,
            "entries": total_entries,
            "tenants": len(self._memory),
            "hits": self._hits,
            "misses": self._misses,
            "skips": self._skips,
            "hit_rate": round(self._hits / lookups, 4) if lookups else 0.0,
            "stores": self._stores,
            "evictions": self._evictions,
            "redis_errors": self._redis_errors,
        }
