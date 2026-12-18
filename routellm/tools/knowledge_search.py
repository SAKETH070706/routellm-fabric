"""Local knowledge-base search tool using TF-IDF and cosine similarity.

Invariant I8: Tool outputs always return untrusted=True and include explicit source IDs.
"""

from __future__ import annotations

import importlib
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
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
        upload_dir: Path | str | None = None,
        chunk_size: int = 380,
        overlap: int = 60,
    ) -> None:
        self._knowledge_dir = Path(knowledge_dir) if knowledge_dir is not None else None
        self._upload_dir = Path(upload_dir) if upload_dir is not None else None
        self._top_k = top_k
        self._min_score = min_score
        self._chunk_size = chunk_size
        self._overlap = overlap
        self._docs: dict[str, str] = {}
        self._uploaded_ids: set[str] = set()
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

        if self._upload_dir is not None and self._upload_dir.exists():
            for file_path in sorted(self._upload_dir.glob("*.json")):
                if not file_path.is_file():
                    continue
                try:
                    payload = json.loads(file_path.read_text(encoding="utf-8"))
                    source_id = str(payload.get("source_id") or "").strip()
                    content = str(payload.get("text") or "").strip()
                    if source_id and content:
                        docs[source_id] = content
                        self._uploaded_ids.add(source_id)
                except Exception:
                    continue

        if not docs and not extra_docs:
            for name, content in _DEFAULT_SEED_DOCS:
                docs[name] = content

        for name, content in extra_docs.items():
            if content.strip():
                docs[name] = content.strip()

        self._docs = docs
        self._reindex()

    def _reindex(self) -> None:
        self._chunks = []
        self._doc_lengths = {}
        self._vectorizer = None
        self._tfidf_matrix = None
        self._use_sklearn = False
        self._fallback_idf = {}
        self._fallback_vecs = []

        for source_id, content in self._docs.items():
            self._doc_lengths[source_id] = len(content)
            for idx, chunk in enumerate(
                _chunk_text(content, chunk_size=self._chunk_size, overlap=self._overlap)
            ):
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

    @staticmethod
    def _upload_slug(source_id: str) -> str:
        safe = re.sub(r"[^a-zA-Z0-9._-]+", "_", Path(source_id).name).strip("._")
        return safe or "uploaded_doc"

    def add_document(
        self, source_id: str, text: str, *, persist: bool = True
    ) -> dict[str, Any]:
        """Index an uploaded document into the live TF-IDF store."""
        clean_id = Path(source_id).name.strip() or "uploaded_doc"
        cleaned_text = text.strip()
        if not cleaned_text:
            raise ValueError(f"Document '{clean_id}' has no extractable text.")

        self._docs[clean_id] = cleaned_text
        self._uploaded_ids.add(clean_id)

        if persist and self._upload_dir is not None:
            self._upload_dir.mkdir(parents=True, exist_ok=True)
            meta_path = self._upload_dir / f"{self._upload_slug(clean_id)}.json"
            meta_path.write_text(
                json.dumps({"source_id": clean_id, "text": cleaned_text}),
                encoding="utf-8",
            )

        self._reindex()
        chunk_count = sum(1 for c in self._chunks if c.source_id == clean_id)
        return {
            "source_id": clean_id,
            "char_count": len(cleaned_text),
            "chunk_count": chunk_count,
            "uploaded": True,
        }

    def remove_document(self, source_id: str) -> bool:
        """Remove an uploaded document from the live TF-IDF store."""
        clean_id = Path(source_id).name.strip()
        if clean_id not in self._uploaded_ids:
            return False

        self._uploaded_ids.discard(clean_id)
        self._docs.pop(clean_id, None)
        if self._upload_dir is not None:
            meta_path = self._upload_dir / f"{self._upload_slug(clean_id)}.json"
            if meta_path.exists():
                meta_path.unlink()
        self._reindex()
        return True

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
                "uploaded": doc_id in self._uploaded_ids,
            }
            for doc_id in sorted(self._doc_lengths)
        ]

    @property
    def document_count(self) -> int:
        return len(self._doc_lengths)

    def search(
        self,
        query: str,
        top_k: int | None = None,
        source_ids: Sequence[str] | None = None,
    ) -> list[KnowledgeHit]:
        """Search indexed chunks by TF-IDF cosine similarity."""
        if not query.strip() or not self._chunks:
            return []
        k = top_k if top_k is not None else self._top_k
        allowed = set(source_ids) if source_ids else None

        if self._use_sklearn and self._vectorizer is not None:
            sk_pair = importlib.import_module("sklearn.metrics.pairwise")
            q_vec = self._vectorizer.transform([query])
            sims = sk_pair.cosine_similarity(q_vec, self._tfidf_matrix)[0]
            scored = [
                (idx, float(sims[idx]))
                for idx, chunk in enumerate(self._chunks)
                if allowed is None or chunk.source_id in allowed
            ]
        else:
            q_tokens = _TOKEN_RE.findall(query.lower())
            q_vec_fb = self._to_fallback_vec(q_tokens)
            scored = []
            for idx, doc_vec in enumerate(self._fallback_vecs):
                if allowed is not None and self._chunks[idx].source_id not in allowed:
                    continue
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

        # When scoped to specific uploaded files (e.g. "summarize this PDF"),
        # return leading chunks if lexical TF-IDF similarity is below min_score.
        if not hits and allowed:
            for idx, _score in scored[:k]:
                chunk = self._chunks[idx]
                hits.append(
                    KnowledgeHit(
                        chunk_id=chunk.chunk_id,
                        source_id=chunk.source_id,
                        score=round(_score, 4),
                        text=chunk.text,
                    )
                )
        return hits

    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult:
        """Execute TF-IDF knowledge retrieval satisfying Tool Protocol."""
        query = latest_user_text(req.messages)
        doc_ids_raw = req.metadata.get("document_ids")
        source_ids = (
            [str(d) for d in doc_ids_raw if isinstance(d, str) and d.strip()]
            if isinstance(doc_ids_raw, list)
            else None
        )
        hits = self.search(query, source_ids=source_ids)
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
