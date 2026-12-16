# AGENTS.md — RouteLLM Fabric Coding Agent Instructions

This repository contains **RouteLLM Fabric**, an OpenAI-compatible LLM cost-quality routing gateway built by a 6-person team across isolated modules (`M1`–`M6`).

Every AI coding agent operating in this repository MUST read and obey these rules before generating or modifying any file.

---

## 1. Mandatory Reading Order
1. Read `docs/BLUEPRINT.md` (specifically Sections 4, 8, 9, 10, and the sections listed under your module in Section 14).
2. Read `routellm/contracts/models.py` to see exact Pydantic schemas, enums, and `Protocol` interfaces.
3. Do not invent field names, error codes, config keys, or API routes. If anything in the spec is ambiguous, stop and ask the developer before writing code.

---

## 2. Hard Boundaries & File Ownership
- **`routellm/contracts/` is FROZEN.** Never modify, add, or delete files inside `routellm/contracts/`. If a change is required, write a short change request for M1 and use a local adapter in your own package in the meantime.
- **Edit ONLY your assigned module's directories:**
  - **M1 (Gateway, Router & DB):** `routellm/contracts/`, `routellm/stubs/`, `routellm/gateway/`, `routellm/router/`, `routellm/db/`, `config/`, `Makefile`, `tests/contract/`, `tests/router/`, `tests/gateway/`, `tests/e2e/`, `docs/adr/`
  - **M2 (Providers, Resilience & Platform):** `routellm/providers/`, `deploy/`, `.github/workflows/`, `tests/providers/`, `tests/chaos/`, `tests/load/`
  - **M3 (Intelligence, Tools & Cache):** `routellm/analyzer/`, `routellm/tools/`, `routellm/cache/`, `data/labels/`, `tests/analyzer/`, `tests/tools/`, `tests/cache/`
  - **M4 (Evaluation, Learning & Benchmark):** `routellm/evaluation/`, `routellm/worker/`, `routellm/bench/`, `data/bench/`, `tests/evaluation/`, `tests/bench/`
  - **M5 (Security, Privacy & Governance):** `routellm/security/`, `redteam/`, `tests/security/`
  - **M6 (Dashboard & Documentation):** `dashboard/`, `docs/` (excluding `BLUEPRINT.md` and `docs/adr/`), `assets/`
- **Routing & Database Seams (Avoid Merge Conflicts):**
  - M2 and M5 must export FastAPI `APIRouter` instances and dependencies from their own packages; M1 mounts them in `routellm/gateway/`.
  - Database migrations in `routellm/db/` are coordinated through M1.

---

## 3. Non-Negotiable System Invariants (I1–I11)
1. **I1 (Privacy):** A `RESTRICTED` request is NEVER sent to an external model under any relaxation or fallback path.
2. **I2 (Budget Reservation):** No model call starts without a successful atomic Redis Lua reservation (`reservation:{req_id}:{hop}`) for its worst-case cost. Settled spend per tenant per day never exceeds its cap.
3. **I3 (Output Token Cap):** Every provider call explicitly sets `max_output_tokens <= min(request_cap, model_max)`.
4. **I4 (Bounded Fallback):** Hops never exceed `max_hops` (3), and cumulative cost never exceeds `per_request_cap_usd`.
5. **I5 (Router Integrity):** The router never reads or obeys instructions inside raw user text; it uses computed features only.
6. **I6 (Zero PII/Prompt Logging):** Prompt text, response text, and API keys NEVER appear in logs. Store text only encrypted, and only when tenant `retain_text` is enabled.
7. **I7 (Complete Audit Trail):** Every request—including pre-auth and pre-router blocked requests—produces a decision trace and an audit ledger event.
8. **I8 (Untrusted Tool/KB Context):** Tool outputs and retrieved KB documents are untrusted data; always delimit them inside the `user` role, never the `system` role.
9. **I9 (Strict Timeouts):** Every external HTTP/network call has an explicit timeout. No unbounded `await` anywhere.
10. **I10 (Contract Compliance):** Every `Protocol` implementation must pass `pytest tests/contract`.
11. **I11 (Fail-Closed Budget):** If Redis is unavailable, the budget guard fails closed (denies external model calls).

---

## 4. Coding & Testing Standards
- **Stack:** Python 3.11+, full type hints, `async` I/O, Pydantic v2.
- **Quality Gates:** Code must pass `ruff check .` and `mypy routellm` with zero errors.
- **No Hardcoding:** Never hard-code API keys, model vendor strings, or token prices. Read all values from `config/*.yaml` or environment variables.
- **Offline Deterministic Tests:** All unit and contract tests must run without internet access or real API keys using `MockProvider` or `respx`.
- **Observability:** Expose Prometheus metrics following the naming convention `routellm_<module>_<thing>_<unit>`.
- **Git Discipline:** Never commit directly to `main`. Work on short-lived branches (`m<N>/<feature-name>`).

---

## 5. Starter Prompt for Teammates (Copy-Paste Into Your AI Agent)

> "Read `AGENTS.md`, `routellm/contracts/models.py`, and the sections of `docs/BLUEPRINT.md` assigned to **Module M[X]** (Section 14.[X]). I am working on branch `m[X]/[task-name]` and only own the directories listed for M[X]. Before writing code, list the files you plan to create/edit and confirm how they satisfy the `Protocol` interface in `routellm/contracts/models.py`. Build **[specific task, e.g., the PII detector with Verhoeff/Luhn validation]** along with unit tests in `tests/[module]/`."