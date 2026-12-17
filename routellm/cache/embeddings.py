"""CPU embedding backend with sentence-transformers/all-MiniLM-L6-v2 and offline fallback."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import math
import re
from typing import Any

from routellm.analyzer.preprocessing import normalize_text

_WORD_RE = re.compile(r"[a-z0-9]+")


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length float vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (na * nb)))


class HashingEmbeddingFallback:
    """Deterministic offline L2-normalized character/word n-gram projection embeddings."""

    def __init__(self, dim: int = 384) -> None:
        self._dim = dim

    @property
    def dim(self) -> int:
        return self._dim

    def embed_sync(self, text: str) -> list[float]:
        norm_text = normalize_text(text).lower()
        vec = [0.0] * self._dim
        if not norm_text:
            return vec

        words = _WORD_RE.findall(norm_text)
        # Word unigrams + bigrams + char 3-grams give solid paraphrase sensitivity offline
        tokens: list[tuple[str, float]] = [(f"w:{w}", 1.5) for w in words]
        for i in range(len(words) - 1):
            tokens.append((f"bg:{words[i]}_{words[i + 1]}", 1.2))
        padded = f" {norm_text} "
        for i in range(max(0, len(padded) - 2)):
            tokens.append((f"c3:{padded[i : i + 3]}", 0.4))

        for tok, weight in tokens:
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self._dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [round(v / norm, 6) for v in vec]
        return vec


class EmbeddingBackend:
    """Lazy-loading embedding provider with graceful fallback if sentence-transformers fails."""

    def __init__(
        self,
        model_name: str = "sentence-transformers/all-MiniLM-L6-v2",
        enable_sentence_transformers: bool = True,
        dim: int = 384,
    ) -> None:
        self._model_name = model_name
        self._enable_st = enable_sentence_transformers
        self._fallback = HashingEmbeddingFallback(dim=dim)
        self._st_model: Any = None
        self._st_attempted = False

    def _load_st_model(self) -> Any:
        if not self._enable_st:
            return None
        if not self._st_attempted:
            self._st_attempted = True
            try:
                st_mod = importlib.import_module("sentence_transformers")
                # Never block or crash if local cache doesn't have weights offline
                self._st_model = st_mod.SentenceTransformer(
                    self._model_name,
                    device="cpu",
                    local_files_only=True,
                )
            except Exception:
                self._st_model = None
        return self._st_model

    @property
    def backend_name(self) -> str:
        if self._load_st_model() is not None:
            return f"sentence-transformers:{self._model_name}"
        return "hashing-fallback-384d"

    @property
    def using_sentence_transformers(self) -> bool:
        return self._load_st_model() is not None

    def embed_sync(self, text: str) -> list[float]:
        model = self._load_st_model()
        if model is not None:
            try:
                arr = model.encode(
                    normalize_text(text),
                    normalize_embeddings=True,
                    show_progress_bar=False,
                )
                return [float(x) for x in arr.tolist()]
            except Exception:
                pass
        return self._fallback.embed_sync(text)

    async def embed(self, text: str) -> list[float]:
        """Compute embedding off the asyncio event loop."""
        return await asyncio.to_thread(self.embed_sync, text)
