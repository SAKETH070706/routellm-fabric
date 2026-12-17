"""M3 Cache package: embeddings, exact SHA-256 cache, and semantic similarity cache."""

from routellm.cache.embeddings import (
    EmbeddingBackend,
    HashingEmbeddingFallback,
    cosine_similarity,
)
from routellm.cache.exact_cache import (
    ExactCache,
    ExactCacheEntry,
    compute_context_hash,
    compute_exact_key_hash,
)
from routellm.cache.semantic_cache import (
    CacheEligibility,
    SemanticCache,
    SemanticCacheEntry,
    SemanticCacheHit,
    check_cache_eligibility,
)

__all__ = [
    "CacheEligibility",
    "EmbeddingBackend",
    "ExactCache",
    "ExactCacheEntry",
    "HashingEmbeddingFallback",
    "SemanticCache",
    "SemanticCacheEntry",
    "SemanticCacheHit",
    "check_cache_eligibility",
    "compute_context_hash",
    "compute_exact_key_hash",
    "cosine_similarity",
]
