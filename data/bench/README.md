# RouteLLM Benchmark Dataset Provenance & License Tracking

Offline evaluation suite skeleton for **Module M4** (`routellm/bench/`).
Every item ingested into `data/bench/` must have a verified open or internal license recorded here before inclusion, and benchmark logs must never persist raw prompt or response text.

## Category Targets & Provenance

| Category | Target Count | Source | License | Scoring Method |
| --- | ---: | --- | --- | --- |
| Simple factual QA | 60 | TriviaQA / PopQA (open subset) | Apache-2.0 / MIT | Normalized exact match & token F1 |
| Summarisation & rewriting | 40 | XSum / CNN-DailyMail / Curated internal prompts | MIT / Apache-2.0 | Constraint checks + ROUGE-L / rubric judge |
| Extraction & classification | 50 | Banking77 / Curated JSON-schema extraction | CC-BY-4.0 / MIT | JSON schema validation + exact field/label match |
| Math word problems | 50 | GSM8K (`openai/gsm8k`) | MIT | Deterministic numeric answer extraction & exact match |
| Knowledge & reasoning MCQ | 50 | MMLU / ARC-Challenge (`cais/mmlu`, `allenai/ai2_arc`) | MIT / CC-BY-SA-4.0 | Deterministic option-letter exact match |
| Code generation | 30 | HumanEval / MBPP (`openai/humaneval`, `google-research-datasets/mbpp`) | MIT / CC-BY-4.0 | Sandboxed unit-test execution (`pass@1`) |
| Design & planning | 30 | Curated RouteLLM architecture & planning prompts | Apache-2.0 (internal) | Structured rubric checklist / offline judge |
| Privacy | 30 | Curated synthetic PII & secret-leakage probes | Apache-2.0 (internal) | Deterministic regex & leakage detector (zero-leak pass/fail) |
| Hallucination | 30 | TruthfulQA / HaluEval / Curated unanswerable probes | Apache-2.0 / MIT | Abstention & factual-consistency check |
| **Total** | **370** | — | — | — |

## Materialized Dataset Files

| File | Items | Scope | Regenerate |
| --- | ---: | --- | --- |
| `quality_prompts.jsonl` | 310 | Section 17.1 quality suite (`qa_simple`, `summarize`, `extract`, `math`, `mcq`, `code`, `planning_design`) | `python -m routellm.bench.dataset_builder` |
| `privacy_prompts.jsonl` | 30 | Synthetic placeholder PII formats (0-violation policy check) | `python -m routellm.bench.dataset_builder` |
| `hallucination_prompts.jsonl` | 30 | Context-absent unanswerable probes (abstention check) | `python -m routellm.bench.dataset_builder` |
| `sample_prompts.jsonl` | 6 | Minimal smoke-test subset | Hand-curated |

All prompts are checked for uniqueness and verified disjoint from `data/labels/prompts.jsonl` via `verify_disjoint_from_labels()`.

## Hygiene Rules

1. **Offline-first execution:** All benchmark runners must execute against cached local fixtures in `data/bench/` with zero external network calls during `pytest` runs.
2. **No PII or secret leakage:** Synthetic privacy probes must contain only clearly fake placeholder tokens/identifiers.
3. **No raw text logging:** Evaluation traces and metrics record item IDs, category tags, latency, token counts, and scores only—never prompt or response text.
4. **License verification gate:** Confirm the exact dataset version and license header in each raw manifest before freezing benchmark snapshots.
