# M3 — Prompt Intelligence, Tools & Semantic Memory Cache

Module **M3** implements prompt preprocessing, complexity & intent classification, PII detection/redaction, safe tool detection & execution, exact & semantic caching, and integration adapters within the `routellm-fabric` repository boundaries:

- `routellm/analyzer/`: preprocessing, complexity v0/v1, intent v0/v1 (11 categories), privacy detector (Verhoeff/Luhn + regex + optional spaCy/Presidio), `RequestAnalyzer` (`Analyzer` Protocol), `PrivacyRedactor` (`Redactor` Protocol), `M3Pipeline`, `M1`–`M6` adapters, FastAPI router (`/api/v1/m3/*`), and standalone server (`routellm/analyzer/server.py`).
- `routellm/tools/`: `ToolDetector`, `CalculatorTool` (safe AST parser, never `eval()`), `KnowledgeSearchTool` (TF-IDF + cosine similarity over chunked local documents), `WebSearchTool` (disabled by default, SSRF/private-IP guard).
- `routellm/cache/`: `EmbeddingBackend` (`sentence-transformers/all-MiniLM-L6-v2` with deterministic 384-d offline hashing fallback), `ExactCache` (SHA-256 + Redis + in-memory TTL LRU fallback), `SemanticCache` (cosine similarity + tenant isolation + privacy/context/time-sensitivity/task exclusions).
- `data/labels/`: 440 synthetic non-PII labeled prompts (`prompts.jsonl`), versioned TF-IDF + LogisticRegression artifacts (`intent_v1.joblib`, `difficulty_v1.joblib`), and evaluation report (`eval_report.json`).

## Standalone Startup & Swagger

```bash
uvicorn routellm.analyzer.server:app --host 127.0.0.1 --port 8003
```

- Swagger UI: `http://127.0.0.1:8003/docs`
- Endpoints:
  - `POST /api/v1/m3/analyze`
  - `POST /api/v1/m3/process`
  - `POST /api/v1/m3/cache/search`
  - `GET /api/v1/m3/stats`
  - `GET /api/v1/m3/health`
  - `GET /api/v1/m3/knowledge`
  - `DELETE /api/v1/m3/cache`

## Running Tests

```bash
pytest tests/analyzer tests/tools tests/cache -q
```
