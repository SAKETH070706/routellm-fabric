# Architecture Decision Records (RouteLLM Fabric)

Summary of binding architectural decisions (Section 4.4 of `docs/BLUEPRINT.md`):

- **ADR-1: OpenAI-Compatible API** — `POST /v1/chat/completions` and `GET /v1/models` follow OpenAI schemas with an added `x_routellm` (`RouteMeta`) block so any OpenAI SDK or `curl` works out of the box.
- **ADR-2: Config-Driven Model Registry** — Model names, prices, and priors live in `config/models.yaml` (validated by `ConfigStore` and mirrored to PostgreSQL); zero code changes to swap models.
- **ADR-3: Deterministic + Small-ML Router** — `PolicyRouter` uses computed features and hard constraints (`H1–H6`), never raw user text in an LLM, preventing prompt-injection steering (`I5`).
- **ADR-4: First-Class Mock Provider** — Deterministic seeded `MockProvider` supports latency, failures, quality, and drift control via `/admin/mock/control` for $0 CI, chaos, and load tests.
- **ADR-5: Reserve-Then-Settle Budgeting in Redis Lua** — Atomic per-hop (`reservation:{req_id}:{hop}`) and cumulative (`req_total:{req_id}`) micro-USD reservation prevents concurrent overspend (`I2`, `I11`).
- **ADR-6: Two-Stage Evaluation** — Free deterministic sync gate on every call (`Evaluator.gate`), plus sampled async judge (`worker`) with separate bounded overhead budget.
- **ADR-7: Decision Trace for Every Request** — Every request (including blocked requests, `I7`) persists a `DecisionRecord` with candidates, rejections, reason codes, and policy versions.
- **ADR-8: Postgres Source of Truth, Redis Rebuildable** — `AsyncBatchedWriter` persists non-blocking batches to PostgreSQL; Redis counters reconcile periodically from Postgres.
- **ADR-9: Contract-First Parallelism** — `routellm/contracts/models.py` is frozen (`contracts-v1`) so M1–M6 build in parallel against `routellm/stubs/`.
- **ADR-10: Beta Posteriors over `(model, task_class, bucket)`** — Data-efficient, explainable quality estimation with shrinkage and EWMA drift detection.
