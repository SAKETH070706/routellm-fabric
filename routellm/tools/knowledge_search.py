"""Local knowledge-base search tool using TF-IDF and cosine similarity.

Invariant I8: Tool outputs always return untrusted=True and include explicit source IDs.
"""

from __future__ import annotations

import importlib
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from routellm.analyzer.preprocessing import latest_user_text
from routellm.contracts.models import AnalysisResult, RouteRequest, ToolResult

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")

_DEFAULT_SEED_DOCS: tuple[tuple[str, str], ...] = (
    (
        "routellm_architecture.md",
        "RouteLLM Fabric is an OpenAI-compatible cost-quality LLM routing gateway. "
        "It routes requests across Small (S), Medium (M), Large (L), and Local model tiers "
        "using hard filters (H1 health, H2 privacy, H3 capability, H4 budget, H5 latency, "
        "H6 premium quota) and weighted utility scoring. RESTRICTED requests never leave "
        "for external models.",
    ),
    (
        "privacy_and_pii_policy.md",
        "RouteLLM Privacy Policy defines four privacy classes: PUBLIC, INTERNAL, SENSITIVE, "
        "and RESTRICTED. Emails, phone numbers, Indian mobile numbers, UPI IDs, and IP addresses "
        "are classified as SENSITIVE and redacted to typed placeholders before external routing "
        "unless tenant policy is local_only. Aadhaar, PAN, credit cards, IFSC, bank accounts, "
        "and API keys are RESTRICTED and only allowed on local models.",
    ),
    (
        "caching_and_tools_guide.md",
        "M3 provides exact SHA-256 caching and semantic cosine-similarity caching with strict "
        "per-tenant isolation. Sensitive, restricted, personalized, time-sensitive, math, code, "
        "and extraction prompts are excluded from semantic cache reuse. The calculator uses a "
        "safe AST evaluator without eval(), and local knowledge search uses TF-IDF cosine "
        "similarity over chunked documents.",
    ),
    (
        "fallback_and_resilience.md",
        "When an upstream provider fails or times out, PolicyRouter selects lateral fallback "
        "on the same tier first, or upward fallback on quality gate rejection, bounded by "
        "max_hops=3 and per_request_cap_usd. Circuit breakers track failure windows and open "
        "for 30 seconds before probing in half-open state.",
    ),
)


@dataclass(frozen=True)
class KnowledgeChunk:
    """Single indexed text chunk with source document metadata."""

    chunk_id: str
    source_id: str
    text: str


@dataclass(frozen=True)
class KnowledgeHit:
    """Search hit returned by KnowledgeSearchTool."""

    chunk_id: str
    source_id: str
    score: float
    text: str


def _chunk_text(text: str, chunk_size: int = 380, overlap: int = 60) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    step = max(50, chunk_size - overlap)
    while start < len(cleaned):
        end = min(len(cleaned), start + chunk_size)
        chunks.append(cleaned[start:end])
        if end == len(cleaned):
            break
        start += step
    return chunks


class KnowledgeSearchTool:
    """Local TF-IDF + cosine similarity retriever satisfying the Tool Protocol."""

    name: str = "kb_retrieval"

    def __init__(
        self,
        knowledge_dir: Path | str | None = None,
        top_k: int = 4,
        min_score: float = 0.05,
        extra_docs: dict[str, str] | None = None,
    ) -> None:
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self._top_k = top_k
        self._min_score = min_score
        self._chunks: list[KnowledgeChunk] = []
        self._doc_lengths: dict[str, int] = {}
        self._vectorizer: Any = None
        self._tfidf_matrix: Any = None
        self._use_sklearn = False
        self._fallback_idf: dict[str, float] = {}
        self._fallback_vecs: list[dict[str, float]] = []
        self._load_and_index(extra_docs or {})

    def _load_and_index(self, extra_docs: dict[str, str]) -> None:
        docs: dict[str, str] = {}
        if self._knowledge_dir is not None and self._knowledge_dir.exists():
            for file_path in sorted(self._knowledge_dir.glob("*")):
                if file_path.is_file() and file_path.suffix.lower() in (".txt", ".md"):
                    content = file_path.read_text(encoding="utf-8", errors="ignore").strip()
                    if content:
                        docs[file_path.name] = content

        if not docs and not extra_docs:
            for name, content in _DEFAULT_SEED_DOCS:
                docs[name] = content

        for name, content in extra_docs.items():
            if content.strip():
                docs[name] = content.strip()

        self._chunks = []
        self._doc_lengths = {}
        for source_id, content in docs.items():
            self._doc_lengths[source_id] = len(content)
            for idx, chunk in enumerate(_chunk_text(content)):
                self._chunks.append(
                    KnowledgeChunk(
                        chunk_id=f"{source_id}#chunk_{idx}",
                        source_id=source_id,
                        text=chunk,
                    )
                )

        if not self._chunks:
            return

        corpus = [c.text for c in self._chunks]
        try:
            sk_text = importlib.import_module("sklearn.feature_extraction.text")
            self._vectorizer = sk_text.TfidfVectorizer(
                stop_words="english",
                ngram_range=(1, 2),
                lowercase=True,
            )
            self._tfidf_matrix = self._vectorizer.fit_transform(corpus)
            self._use_sklearn = True
        except Exception:
            self._use_sklearn = False
            self._build_fallback_index(corpus)

    def _build_fallback_index(self, corpus: list[str]) -> None:
        tokenized = [_TOKEN_RE.findall(doc.lower()) for doc in corpus]
        n_docs = len(tokenized)
        df: Counter[str] = Counter()
        for tokens in tokenized:
            for tok in set(tokens):
                df[tok] += 1
        self._fallback_idf = {
            tok: math.log((1 + n_docs) / (1 + freq)) + 1.0 for tok, freq in df.items()
        }
        self._fallback_vecs = [self._to_fallback_vec(tokens) for tokens in tokenized]

    def _to_fallback_vec(self, tokens: list[str]) -> dict[str, float]:
        tf = Counter(tokens)
        vec = {tok: count * self._fallback_idf.get(tok, 1.0) for tok, count in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm > 0:
            vec = {k: v / norm for k, v in vec.items()}
        return vec

    def list_documents(self) -> list[dict[str, Any]]:
        """List indexed knowledge documents and chunk counts for GET /api/v1/m3/knowledge."""
        chunk_counts: Counter[str] = Counter(c.source_id for c in self._chunks)
        return [
            {
                "source_id": doc_id,
                "char_count": self._doc_lengths.get(doc_id, 0),
                "chunk_count": chunk_counts[doc_id],
            }
            for doc_id in sorted(self._doc_lengths)
        ]

    @property
    def document_count(self) -> int:
        return len(self._doc_lengths)

    def search(self, query: str, top_k: int | None = None) -> list[KnowledgeHit]:
        """Search indexed chunks by TF-IDF cosine similarity."""
        if not query.strip() or not self._chunks:
            return []
        k = top_k if top_k is not None else self._top_k

        if self._use_sklearn and self._vectorizer is not None:
            sk_pair = importlib.import_module("sklearn.metrics.pairwise")
            q_vec = self._vectorizer.transform([query])
            sims = sk_pair.cosine_similarity(q_vec, self._tfidf_matrix)[0]
            scored = [(idx, float(sims[idx])) for idx in range(len(self._chunks))]
        else:
            q_tokens = _TOKEN_RE.findall(query.lower())
            q_vec_fb = self._to_fallback_vec(q_tokens)
            scored = []
            for idx, doc_vec in enumerate(self._fallback_vecs):
                sim = sum(q_vec_fb.get(tok, 0.0) * val for tok, val in doc_vec.items())
                scored.append((idx, float(sim)))

        scored.sort(key=lambda item: item[1], reverse=True)
        hits: list[KnowledgeHit] = []
        for idx, score in scored[:k]:
            if score < self._min_score:
                continue
            chunk = self._chunks[idx]
            hits.append(
                KnowledgeHit(
                    chunk_id=chunk.chunk_id,
                    source_id=chunk.source_id,
                    score=round(score, 4),
                    text=chunk.text,
                )
            )
        return hits

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        """Execute TF-IDF knowledge retrieval satisfying Tool Protocol."""
        query = latest_user_text(req.messages)
        hits = self.search(query)
        if not hits:
            return ToolResult(
                tool=self.name,
                ok=False,
                output="No relevant documents found in local knowledge base.",
                untrusted=True,
                cost_usd=0.0,
            )

        lines = [
            f"[{h.chunk_id} | score={h.score:.3f}] {h.text}"
            for h in hits
        ]
        return ToolResult(
            tool=self.name,
            ok=True,
            output="\n".join(lines),
            untrusted=True,
            cost_usd=0.0,
        )
