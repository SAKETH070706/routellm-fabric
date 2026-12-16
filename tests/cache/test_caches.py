"""Tests for M3 exact cache, semantic cache, embedding fallback, and tenant isolation."""

from __future__ import annotations

import builtins
from typing import Any

import pytest

from routellm.cache.embeddings import EmbeddingBackend, cosine_similarity
from routellm.cache.exact_cache import ExactCache
from routellm.cache.semantic_cache import SemanticCache
from routellm.contracts.models import PrivacyClass


class _FailingRedis:
    async def get(self, key: str) -> Any:
        raise ConnectionError("Redis unavailable")

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        raise ConnectionError("Redis unavailable")

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        raise ConnectionError("Redis unavailable")

    async def expire(self, key: str, ttl: int) -> None:
        raise ConnectionError("Redis unavailable")

    async def scan_iter(self, match: str = "*") -> Any:
        raise ConnectionError("Redis unavailable")
        yield  # pragma: no cover

    async def ping(self) -> bool:
        raise ConnectionError("Redis unavailable")


@pytest.mark.asyncio
async def test_exact_cache_tenant_isolation_privacy_ttl_and_redis_fallback() -> None:
    cache = ExactCache(redis_client=_FailingRedis(), ttl_s=60, version="v1")

    # Store for tenant_a
    stored = await cache.set(
        tenant_id="tenant_a",
        prompt="  What is   Python? ",
        response_text="Python is a programming language.",
        privacy=PrivacyClass.PUBLIC,
        intent="question_answering",
        task_class="qa_simple",
        model_id="mock-s",
        context_hash="ctx1",
    )
    assert stored is True

    # Normalized exact match hits for tenant_a despite whitespace/casing differences
    hit = await cache.get("tenant_a", "what is python?", PrivacyClass.PUBLIC, context_hash="ctx1")
    assert hit is not None
    assert hit.response_text == "Python is a programming language."

    # Tenant B NEVER sees Tenant A's entry
    miss_b = await cache.get(
        "tenant_b", "What is Python?", PrivacyClass.PUBLIC, context_hash="ctx1"
    )
    assert miss_b is None

    # Context mismatch misses
    miss_ctx = await cache.get(
        "tenant_a", "What is Python?", PrivacyClass.PUBLIC, context_hash="ctx2"
    )
    assert miss_ctx is None

    # Sensitive/PII prompts are NEVER cached
    stored_pii = await cache.set(
        tenant_id="tenant_a",
        prompt="My email is alice@example.com",
        response_text="ok",
        privacy=PrivacyClass.SENSITIVE,
        intent="general",
        task_class="chat",
        model_id="mock-s",
        pii_detected=True,
    )
    assert stored_pii is False

    # Version mismatch does not leak old entries
    v2_cache = ExactCache(redis_client=None, ttl_s=60, version="v2")
    assert await v2_cache.get("tenant_a", "What is Python?", PrivacyClass.PUBLIC) is None

    # TTL expiration removes expired entries
    short_cache = ExactCache(ttl_s=0)
    await short_cache.set(
        tenant_id="tenant_a",
        prompt="temp",
        response_text="temp_ans",
        privacy=PrivacyClass.PUBLIC,
        intent="general",
        task_class="chat",
        model_id="mock-s",
        ttl_s=0,
    )
    assert await short_cache.get("tenant_a", "temp", PrivacyClass.PUBLIC) is None


@pytest.mark.asyncio
async def test_semantic_cache_similarity_exclusions_and_isolation() -> None:
    embedder = EmbeddingBackend(enable_sentence_transformers=False)
    sem = SemanticCache(
        embedding_backend=embedder,
        redis_client=_FailingRedis(),
        threshold=0.80,
        ttl_s=300,
    )

    # Store PUBLIC QA entry for tenant_a
    elig = await sem.store(
        tenant_id="tenant_a",
        prompt="Explain microservices architecture in cloud systems",
        response_text="Microservices split applications into independent services.",
        privacy=PrivacyClass.PUBLIC,
        intent="explanation",
        task_class="qa_simple",
        model_id="mock-s",
        context_hash="sys_default",
    )
    assert elig.eligible is True

    # Semantically very similar prompt hits for tenant_a
    hit = await sem.lookup(
        tenant_id="tenant_a",
        prompt="Explain microservices architecture in cloud system",
        privacy=PrivacyClass.PUBLIC,
        task_class="qa_simple",
        context_hash="sys_default",
    )
    assert hit is not None
    assert hit.similarity >= 0.80

    # Different tenant NEVER hits
    miss_tenant = await sem.lookup(
        tenant_id="tenant_b",
        prompt="Explain microservices architecture in cloud systems",
        privacy=PrivacyClass.PUBLIC,
        task_class="qa_simple",
        context_hash="sys_default",
    )
    assert miss_tenant is None

    # Incompatible context NEVER hits
    miss_ctx = await sem.lookup(
        tenant_id="tenant_a",
        prompt="Explain microservices architecture in cloud systems",
        privacy=PrivacyClass.PUBLIC,
        task_class="qa_simple",
        context_hash="different_system_prompt",
    )
    assert miss_ctx is None

    # Exclusions: personalized, time-sensitive, math/code/extract, sensitive, unvalidated tool
    for bad_prompt, priv, tc, unval in [
        ("What is my account balance?", PrivacyClass.PUBLIC, "qa_simple", False),
        ("What is the weather today?", PrivacyClass.PUBLIC, "qa_simple", False),
        ("Calculate 5 * 5", PrivacyClass.PUBLIC, "math", False),
        ("Write python code for sort", PrivacyClass.PUBLIC, "code", False),
        ("Email a@b.com", PrivacyClass.SENSITIVE, "qa_simple", False),
        ("Explain something", PrivacyClass.PUBLIC, "qa_simple", True),
    ]:
        res = await sem.store(
            tenant_id="tenant_a",
            prompt=bad_prompt,
            response_text="should not cache",
            privacy=priv,
            intent="general",
            task_class=tc,
            model_id="mock-s",
            tool_failed_or_unvalidated=unval,
        )
        assert res.eligible is False

    # M4 feedback invalidates low-quality entry
    assert hit is not None
    removed = await sem.apply_quality_feedback("tenant_a", hit.entry.key, accepted=False, score=0.2)
    assert removed is True
    assert (
        await sem.lookup(
            tenant_id="tenant_a",
            prompt="Explain microservices architecture in cloud systems",
            privacy=PrivacyClass.PUBLIC,
            task_class="qa_simple",
            context_hash="sys_default",
        )
        is None
    )


@pytest.mark.asyncio
async def test_embedding_backend_graceful_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "sentence_transformers":
            raise ImportError("Simulated missing sentence_transformers")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    backend = EmbeddingBackend(enable_sentence_transformers=True)
    assert backend.using_sentence_transformers is False
    assert backend.backend_name == "hashing-fallback-384d"

    v1 = await backend.embed("Explain circuit breakers in distributed systems")
    v2 = await backend.embed("Explain circuit breaker in distributed systems")
    v3 = await backend.embed("Recipe for chocolate cake with strawberries")
    assert len(v1) == 384
    assert cosine_similarity(v1, v2) > cosine_similarity(v1, v3)
