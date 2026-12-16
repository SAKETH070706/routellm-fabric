# RouteLLM Fabric: Master Blueprint for PNG10

LLM Cost-Quality Routing Fabric · Team RRR (6 Members) · Tech Lead: Saketh · 10-Day Plan · Version 1.0

## 0. How to use this document

- This is the single source of truth for the repository. Sections 1–4 explain what we build, why, and the architecture. Sections 5–10 are binding technical specs (routing, evaluation, security, data, contracts, API). Sections 11–14 give the requirements, the 6-module split, and a ready-to-paste agent prompt per module. Sections 15–19 give the 10-day plan, team process, testing, demo, and risks.
- Every requirement has an ID (`FR-n` functional, `NFR-n` non-functional). Every module prompt cites them. If a prompt and a spec disagree, the spec wins and the disagreement is logged as a spec issue for contract/spec alignment.
- Not verifiable from the initial problem statement PDFs: the deadline, the submission format, the judging weights, and whether AI coding agents are allowed. Confirm all four on Day 0 (Section 16). Also verify every provider model name, simulated/real price, and free-tier rate limit on the provider's official documentation on Day 1.

## 1. Executive summary and assessment

**What PNG10 asks.** An agentic routing layer in front of multiple LLMs and tools. Per request it must choose the model and toolset using difficulty, privacy, budget, and latency; evaluate outputs online and adapt to drift; fall back when a model fails, times out, or hallucinates; resist prompt injection and budget-exhaustion attacks; and prove a measurable cost reduction without losing accuracy. Judging is organised in four levels: planning documents (L1), working MVP (L2), intelligence + security + real cloud deployment (L3), scalability + monitoring (L4).

**What the initial Team RRR deck covers.** A clean concept deck: a 7-stage pipeline, three model tiers (small, medium, large), FastAPI + React + PostgreSQL + Redis, and three demo prompts.

**Upgrade goal.** As written, the initial deck covers Level 1 and a thin slice of Level 2. Basic keyword or length routing is what most teams will build. To stand out across Levels 1–4, our implementation adds online drift learning, grounded hallucination handling, prompt-injection and budget-exhaustion defences, authentication, encryption, CI/CD, cloud deployment, semantic caching, monitoring, and a reproducible benchmark proving cost savings vs. quality. The problem statement asks for a *measurable reduction in operational costs without sacrificing accuracy*. Three demo prompts alone do not prove that; a reproducible benchmark does.

**What will make us stand out**

1. **A benchmark and audit report:** ~310 prompts, 8 baselines (including the initial static-rule router), cost and quality with 95% bootstrap confidence intervals, and a cost-vs-quality Pareto curve.
2. **Adversarial defence with numbers:** a 50+ prompt red-team suite with Attack Success Rate (ASR) before and after our defences.
3. **Online learning you can see:** degrade a mock model live, watch drift detection fire and routing shift automatically.
4. **Chaos-tested fallback:** survive a simulated provider outage with at least 99% successful responses.
5. **An OpenAI-compatible gateway:** judges can point any standard OpenAI SDK client or `curl` directly at our endpoint.

**What we will not do.** Train models from scratch, split into microservices, adopt heavy agent frameworks, or spend time on unnecessary UI animations. Ten days with six people rewards a cohesive set of well-integrated, well-tested modules.

## 2. Analysis of PNG10 requirements & gap closure

### 2.1 PNG10 requirements decoded

| PNG10 text | What it requires | How we prove it |
| --- | --- | --- |
| Prompt-complexity filters, semantic intent classifiers | Analyzer producing difficulty, task class, intent, tool needs | Classifier accuracy and AUC on a held-out labelled set |
| Execution harness over a diverse pool of LLMs and external tools | Provider adapters behind one interface, plus a tool runner | 3 external tier routes + 1 local/mock route, 2+ tools |
| Weighted matrix of difficulty, privacy, budget, latency | Hard constraints first, then weighted utility, fully explainable | Decision trace stored per request, property/unit test per constraint |
| Continuous online evaluation, update on performance drift | Sync gate + sampled async judge, Beta posterior updates, drift detector | Drift simulation: degrade a model, routing shifts within N requests |
| Seamless fallback on failure, timeout, low confidence | Circuit breakers, timeouts, bounded escalation chain | Chaos test: provider down, success rate at least 99% |
| Hallucination | Grounded-claim check where context exists, low-confidence flag elsewhere, honest limits | Hallucination test set (answer absent from context) |
| Auditing framework: cost savings vs quality | Benchmark harness, baselines, Pareto curve, generated report | Report with 95% confidence intervals |
| Defend against prompt injection | Layered defence; router cannot be steered by user text | Red-team suite, attack success rate before/after |
| Resource-exhaustion attacks | Token caps, rate limits, atomic budget reservation, abuse detector | Attack scripts: zero spend above tenant cap |

### 2.2 Level 1–4 deliverables

| Level | PNG10 deliverable | Our artifact | Target |
| --- | --- | --- | --- |
| L1 | SRS, architecture + data-flow diagrams, UI wireframes, tech stack + roadmap | `docs/SRS.md` (from Section 11), diagrams (from Section 4), wireframes (M6), this blueprint | Day 1–2, finalised Day 9 |
| L2 | DB schemas, business logic, essential APIs, functional app | Sections 8 and 10; walking skeleton Day 2; MVP gate Day 4 | Day 4 |
| L3 | Advanced AI, authentication, encryption, CI/CD, cloud deployment | Learned router, online learning, injection defence, API keys + JWT, encrypted columns, GitHub Actions, VM deploy | Days 5–7 |
| L4 | Containerised auto-scaling, caching, monitoring and alerts | Docker images, k8s manifests + HPA (demo on kind or k3s), Redis + semantic cache, Prometheus metrics + alert rules | Day 8 |

The schedule is ordered so each level is independently demoable and ready for evaluation.

### 2.3 Gap analysis of the initial deck

| Deck element | Gap | Upgrade in this blueprint |
| --- | --- | --- |
| Request Analyzer 'identifies intent and complexity' | No concrete method | Heuristic v0 (Day 2), embedding classifier v1 (Day 5), measured accuracy |
| Privacy Checker 'detects sensitive information' | No enforcement policy | Four privacy classes with enforcement: redact, local-only, or block; fail closed |
| Routing engine 'weighs five parameters' | No mathematical formula | Section 5: hard constraints, quality floor, weighted utility, explainable trace |
| Response Evaluator 'scores quality' | Judge on every call doubles cost | Two stages: free sync gate on every call, sampled async judge |
| Feedback loop only escalates | No online learning | Beta posterior updates and EWMA drift detection feed back into routing |
| Fallback is 'escalate to stronger' | Does not handle provider outages | Lateral fallback (same tier, other provider), circuit breakers, bounded hops |
| Missing entirely | Required by PNG10 | Abuse and budget defence, injection defence, auth, encryption, audit ledger, CI/CD, cloud deploy, load test, benchmark, tool routing, semantic cache |
| 'PostgreSQL logs' | Undefined schema | Full normalized schema and JSONB decision trace for every request (Section 8) |
| Providers named, models undefined | Cannot be built directly | Config-driven model registry in `config/models.yaml` (Section 10) |

## 3. Product definition

**One sentence.** RouteLLM Fabric is an OpenAI-compatible gateway that, for each request, picks the cheapest model and toolset that clears a quality bar under privacy, budget, and latency constraints, checks the answer, learns from outcomes, falls back safely, and defends itself against abuse.

**Actors.** App developer (calls the API with a key), Admin (dashboard), Attacker (tests injection and budget exhaustion), Judge (evaluates the project via read-only viewer account and reports).

### 3.1 Success metrics (targets; we report measured numbers honestly)

| ID | Metric | Target | Measured by |
| --- | --- | --- | --- |
| NFR-1 | Cost reduction vs always-large baseline | At least 40% on our published benchmark mix | Benchmark report |
| NFR-2 | Quality retention vs always-large | At least 95% (objective tasks: pass rate; open-ended: judge score) | Benchmark report |
| NFR-3 | Router overhead (analysis + routing, excluding provider time) | p95 at most 75 ms | Load test with mock provider |
| NFR-4 | Success rate with one provider down | At least 99% | Chaos script |
| NFR-5 | Privacy | 0 `RESTRICTED` requests sent to an external model; 0 raw PII to external models under redaction policy | Privacy suite |
| NFR-6 | Budget safety | 0 settled spend above tenant cap in the exhaustion suite | Attack scripts |
| NFR-7 | Injection | Attack success rate reported before/after on at least 50 attacks; target at most 10% after | Red-team suite |
| NFR-8 | Throughput | At least 30 req/s sustained with mock provider on a 2 vCPU VM (report measured) | Load test |
| NFR-9 | Reproducibility | One command (`make demo`) starts everything with seeded data | CI smoke test |

The 40% and 95% targets depend on the prompt mix. Real traffic skews easy, which favours routing; an all-hard benchmark shows lower savings. We publish the balanced mix and per-category results alongside an easy-heavy and a hard-heavy mix for full transparency.

### 3.2 Scope (MoSCoW)

- **Must:** OpenAI-compatible endpoint, analyzer, router with hard constraints, 3 external routes + local/mock, fallback + circuit breaker, sync gate, budget + rate limit, API-key auth, decision trace + cost logging, dashboard (live feed, cost, quality, latency), benchmark harness + report, docker compose, CI.
- **Should:** learned difficulty model, async judge + posterior updates + drift detector, injection defence + red-team suite, PII redaction + local route, encryption at rest, audit ledger, cloud deploy, semantic cache.
- **Could:** k8s manifests + HPA, Grafana, web-search tool, streaming, tenant admin UI.
- **Won't:** model training from scratch, microservices, fine-tuning, external billing integration.

## 4. Architecture

### 4.1 Style

A modular monolith: one FastAPI application (`api`) whose modules are Python packages behind `Protocol` interfaces, plus one async worker process (`ARQ`), PostgreSQL 16, and Redis 7. With six teammates and ten days, microservices add network, deployment, and debugging overhead without improving judging criteria. Protocol boundaries keep all six modules independently testable and swappable, and Kubernetes can scale the same container image as two Deployments (`api`, `worker`).

### 4.2 Component diagram

```text
 Client apps / React dashboard / curl
            |  HTTPS: OpenAI-compatible /v1/chat/completions + admin API
            v
 +------------------------- FastAPI gateway (api) -------------------------+
 | Edge: TLS proxy, request id, size cap, auth (API key / JWT), rate limit  |
 |                                                                          |
 | [2 Guard-In] -> [3 Analyzer] -> [4 Privacy] -> [5 Cache] -> [6 Tools]    |
 |        -> [7 Router] -> [8 Reserve + Executor] -> [9 Sync Gate]          |
 |                 ^                  |                  |                  |
 |                 +--- [10 Fallback loop, bounded] <----+ (reject / error) |
 |        -> [11 Guard-Out + Settle] -> [12 Respond]                        |
 +--------------------------------------------------------------------------+
     | async writes                         | enqueue
     v                                      v
 PostgreSQL: requests, decisions,        Redis: rate limits, budgets, breaker
 model_calls, evaluations, ledger,       state, cache index, queue, capability
 capability_state                        cache
     ^                                      |
     | reads                                v
 React dashboard (Recharts)      Worker (ARQ): async judge, posterior update,
 Prometheus scrapes /metrics     drift detector, benchmark runner, reports
```

### 4.3 Request lifecycle (binding order)

1. **Edge (M5 auth/limits, M1 wiring).** Authenticate API key, resolve tenant, token-bucket rate limit (requests and tokens), assign `request_id`, reject oversize bodies (default 32,000 characters of input).
2. **Guard-In screen (M5).** Normalise text, compute injection score and abuse score (repetition, compressibility, nesting, size). Block, or flag and harden. Runs before CPU-heavy analysis.
3. **Analyzer (M3).** Compute features, difficulty $d \in [0,1]$, task class, intent, privacy class, PII spans, tools needed, and token estimates. CPU-bound inference runs in a thread pool.
4. **Privacy policy (M1 enforces, M3 detects).** `RESTRICTED`: local models only. `SENSITIVE` or `INTERNAL`: redact spans to typed placeholders, then external is allowed unless tenant policy is `local_only`. No eligible model: return `PRIVACY_BLOCKED` (fail closed).
5. **Cache (M3).** Semantic lookup for `PUBLIC` class, per tenant, excluding deterministic/exact task classes (`math`, `code`, `extract`) unless exact normalized + numeric/entity match holds. Hit: jump to Step 12 with `cache_hit=True`.
6. **Tool step (M1 orchestrates, M3 tools).** If the intent needs a tool and the tenant allows it, run it first. Two calculator modes: pure arithmetic is answered directly by the safe AST calculator (skips the LLM and `TOOL_UNGROUNDED`, $0 cost); mixed prompts pass the tool output to the LLM as untrusted context (`TOOL_UNGROUNDED` verifies the result appears in the answer).
7. **Router (M1).** Hard filters, quality floor, weighted utility, ranked candidates plus explanation (Section 5).
8. **Reserve and execute (M5 reserve, M2 execute).** Atomically reserve the worst-case cost of this hop in Redis Lua, call the model with timeout and `max_output_tokens` set, compute actual cost.
9. **Sync gate (M4).** Free deterministic checks (Section 6.1). Accept goes to Step 11; reject goes to Step 10.
10. **Fallback loop (M1 policy, M2 mechanics).** Pick the next candidate (lateral after an error, upward after a quality reject), bounded by `max_hops`, per-request cost cap, and remaining deadline. Return to Step 8.
11. **Guard-Out and settle (M5).** Scan for canary or system-prompt leakage, secrets, unredacted PII. Restore placeholders. Settle budget with actual cost.
12. **Respond (M1).** OpenAI-shaped body plus an `x_routellm` block: model, tier, cost, baseline cost, savings, latency, hops, flags, decision ID.
13. **Async after response (M4, M5, M1).** Persist request, decision, and calls; append ledger event; enqueue judge sample; worker updates posteriors, runs drift detector, and emits metrics.

**Latency budget (Steps 1–7, p95):** analyzer at most 40 ms, guards at most 15 ms, router at most 5 ms, everything else at most 15 ms; total at most 75 ms (`NFR-3`). Benchmark CPU embedding latency on Day 2; if 2 vCPU cannot sustain $\le 40\text{ ms}$ p95 and $30\text{ req/s}$, use the heuristic-only fast path (`analyzer.mode: fast`).

**Savings accounting.** Every request stores `baseline_cost_usd`: the cost of the same token usage priced at the configured baseline (`ext-large`) model. Gate and judge costs are counted as overhead: `net_savings = savings - routing_overhead_cost`.

### 4.4 Key design decisions

- **ADR-1 OpenAI-compatible API.** Any OpenAI SDK or `curl` works out of the box.
- **ADR-2 Config-driven model registry.** Model names, reference prices, and priors live in YAML (`config/models.yaml`) and mirror to PostgreSQL; zero code changes when swapping providers or free-tier endpoints.
- **ADR-3 Deterministic + small-ML router.** The router never passes raw user text to an LLM to choose a model; it cannot be prompt-injected into picking the largest tier, runs in microseconds, and produces an auditable trace.
- **ADR-4 First-class mock provider.** Scriptable latency, failures, quality, and drift allow CI, chaos, load tests, and live drift demos at $0 cost without hitting free-tier rate limits.
- **ADR-5 Reserve-then-settle budgeting in Redis Lua.** Atomic integer micro-USD reservation against a conservative upper bound (tokenizer count + safety margin + `max_output_tokens`) prevents concurrent overspend within reservation bounds; async judge calls use a separate bounded overhead budget.
- **ADR-6 Two-stage evaluation.** Free sync gate on every call; 10%-sampled async judge for learning keeps overhead bounded.
- **ADR-7 Decision trace for every request.** Candidates, rejections with reason codes, scores, and versions provide complete explainability.
- **ADR-8 Postgres is source of truth; Redis is rebuildable.** Budget counters reconcile periodically from PostgreSQL.
- **ADR-9 Contract-first.** `routellm/contracts` freezes on Day 1 (`contracts-v1`) so all six modules build concurrently against stubs.
- **ADR-10 Beta posteriors over `(model, task_class, difficulty_bucket)`.** Data-efficient, explainable, and responsive to live drift.

### 4.5 Tech stack

| Layer | Choice | Notes |
| --- | --- | --- |
| Backend | Python 3.11, FastAPI, Pydantic v2, uvicorn | async end-to-end |
| Provider HTTP | `httpx.AsyncClient` | pooled connections, per-model timeouts |
| Database | PostgreSQL 16, SQLAlchemy 2 async, Alembic, `asyncpg` | source of truth |
| State | Redis 7 | rate limits, budgets, breaker state, cache index, queue |
| Worker | ARQ | async background jobs on Redis |
| ML | `scikit-learn`; `fastembed` or `sentence-transformers` (CPU) | check RAM on deploy VM on Day 1 (`fastembed` ONNX preferred) |
| Frontend | React, Vite, Tailwind CSS, Recharts | M6 |
| Observability | `prometheus-client`, JSON logs; Grafana optional | metric names `routellm_<module>_<thing>_<unit>` |
| Testing | `pytest`, `pytest-asyncio`, `respx`, `hypothesis`, `locust` or `k6` | offline deterministic tests via mock provider |
| CI/CD | GitHub Actions, `ruff`, `mypy`, `gitleaks` | automated PR checks and container builds |
| Deploy | Docker Compose on free-tier VM with TLS proxy (Caddy); k8s manifests demoed on `kind` or `k3s` | $0 hosting footprint |
| Providers | Groq (free tier), Google AI Studio / Gemini (free tier), OpenAI-compatible endpoints, Ollama (local), Mock | Groq & Gemini both expose OpenAI-compatible endpoints at $0 cost; verify on Day 1 |

### 4.6 Repository layout

```text
routellm/
  contracts/    models, enums, Protocols, error codes          (M1, frozen Day 1)
  stubs/        deterministic stub for every Protocol          (M1)
  gateway/      FastAPI app, routes, middleware, orchestrator  (M1)
  router/       constraints, scoring, ranking, trace           (M1)
  db/           SQLAlchemy models, Alembic migrations          (M1)
  providers/    adapters, mock, registry, breaker, executor    (M2)
  analyzer/     features, difficulty, intent, privacy          (M3)
  tools/        calculator, kb_retrieval, web_search           (M3)
  cache/        semantic cache                                 (M3)
  evaluation/   sync gate, judge, capability store, drift      (M4)
  worker/       ARQ jobs                                       (M4)
  bench/        datasets, baselines, runner, reports           (M4)
  security/     auth, ratelimit, budget, abuse, injection,
                crypto, ledger, output guard                   (M5)
redteam/        attack data + runner                           (M5)
dashboard/      React app                                      (M6)
docs/           BLUEPRINT.md, SRS.md, diagrams, adr            (M6 / M1)
deploy/         Dockerfiles, compose, k8s, prometheus          (M2)
config/         models.yaml, policies.yaml, tools.yaml         (M1)
data/           labels/, bench/                                  (M3 / M4)
assets/         diagrams, figures, slides                        (M6)
.github/        workflows/, CODEOWNERS                             (M2 / M1)
tests/          contract/ e2e/ router/ gateway/ providers/
                analyzer/ tools/ cache/ evaluation/ bench/
                security/ chaos/ load/
```

### 4.7 System invariants (must always hold; each has a dedicated test)

- **I1** A `RESTRICTED` request is never sent to an external model, under any relaxation or fallback.
- **I2** No model call starts without a successful reservation of its worst-case cost. Settled spend per tenant per day never exceeds its cap.
- **I3** Every provider call sets `max_output_tokens` to at most `min(request_cap, model_max)`.
- **I4** Hops never exceed `max_hops` and cumulative request cost never exceeds the per-request cap.
- **I5** The router never reads or obeys instructions inside user text; it uses computed features only.
- **I6** Prompt and response text never appear in logs. They are stored only encrypted, and only when retention is enabled.
- **I7** Every request, including blocked ones, produces exactly one decision trace and one ledger event.
- **I8** Tool output and retrieved text are untrusted: delimited, never placed in the system role.
- **I9** Every external call has a timeout. No unbounded `await` anywhere.
- **I10** Contracts change only through the change protocol in Section 16.3. Every Protocol implementation passes the shared contract tests.
- **I11** If Redis is unavailable, the budget guard fails closed for external models.

## 5. Routing specification (owner M1)

### 5.1 Inputs

Request and analysis `A` (difficulty $d$, task class `tc`, privacy class `p`, tools needed, input tokens $t_{\text{in}}$, expected output tokens $t_{\text{out}}$), policy profile, `TenantState` (remaining budget, per-request cap, premium-share status, privacy policy), and the model registry with live stats (breaker state, latency EWMA, capability posteriors).

### 5.2 Algorithm

**Step A, hard filters.** Every rejected model gets a recorded reason code:

- `H1_HEALTH`: enabled and circuit breaker not open.
- `H2_PRIVACY`: `RESTRICTED` only local; `SENSITIVE` or `INTERNAL` local, or external after redaction if tenant policy is `redact_then_external`.
- `H3_CAPABILITY`: context window at least $t_{\text{in}} + \text{max\_output}$; supports tools if required.
- `H4_BUDGET`: worst-case cost $\le \min(\text{per\_request\_cap}, \text{tenant\_remaining})$.
- `H5_LATENCY`: estimated p95 latency $\le 0.8 \times \text{deadline\_ms}$ (only when a deadline is given).
- `H6_PREMIUM`: tier `L` allowed only while the tenant's premium share is under its cap.

**Relaxation when no candidate survives.** Relax in this order, recording each: (1) `H5_LATENCY`, then (2) `H6_PREMIUM`. **Never relax H1–H4.** If still empty, return a typed error: `PRIVACY_BLOCKED`, `BUDGET_EXHAUSTED`, `NO_CAPABLE_MODEL`, or `UNAVAILABLE`.

**Step B, quality estimate.** $Q(m)$ is the mean of the Beta posterior for the cell `(m, tc, bucket(d))`, where `bucket` is `low` for $d < 0.35$, `mid` for $d < 0.65$, else `high`. If the cell has fewer than 5 observations, shrink toward the parent cell `(m, all_task_classes, same_bucket)`:
$$q = \frac{n \times q_{\text{cell}} + 5 \times q_{\text{parent}}}{n + 5}$$
Priors are pseudo-counts from `models.yaml`. A model flagged degraded by the drift detector has $Q$ multiplied by $0.9$.

**Step C, quality floor.** Keep models with $Q \ge \tau$ (profile value below). If none qualify, keep only the single highest-$Q$ model and set `below_floor = True` in the trace.

**Step D, utility.** For each survivor:
$$U = w_q \times Q - w_c \times C_n - w_l \times L_n$$

- $C_n$ is log-normalised expected cost across survivors:
$$C_n = \frac{\ln C - \ln C_{\min}}{\ln C_{\max} - \ln C_{\min} + 0.0001}$$
- $L_n$ is expected p50 latency divided by the deadline (or min-max normalised across survivors when there is no deadline).
- Expected cost $C = (t_{\text{in}} \times \text{price\_in} + t_{\text{out}} \times \text{price\_out}) / 1,000,000$, where $t_{\text{out}}$ is the class mean output length, capped by `max_output_tokens`. Worst-case cost uses `max_output_tokens`.
- Rank by $U$ descending; ties go to the cheaper model. The top model is chosen; the rest form the ordered fallback list (Section 6.5).

| Profile | $\tau$ | $w_q$ | $w_c$ | $w_l$ |
| --- | --- | --- | --- | --- |
| `economy` | 0.70 | 0.25 | 0.55 | 0.20 |
| `balanced` (default) | 0.80 | 0.45 | 0.35 | 0.20 |
| `quality` | 0.90 | 0.70 | 0.15 | 0.15 |
| `realtime` | 0.70 | 0.30 | 0.15 | 0.55 |

Sweeping $\tau$ from $0.50$ to $0.95$ produces the cost-vs-quality Pareto curve in the benchmark.

**Exploration (optional, learning mode).** In `exploit` mode $Q$ is the posterior mean. In `learning` mode $Q$ is a Thompson sample from the posterior. Never explore for `RESTRICTED` requests or the `quality` profile.

### 5.3 Difficulty estimation (owner M3)

- **v0 (Day 2), heuristic:** weighted sum of log token count, code presence, math symbols, multi-step cues (*first, then, compare, design, trade-offs*), number of constraints, number of questions, and domain keywords, calibrated on the labelled set with logistic regression.
- **v1 (Day 5), learned:** engineered features plus a sentence embedding feed a logistic regression or small gradient-boosting model predicting $P(\text{small model answers acceptably})$. Difficulty $d = 1 - P(\text{small\_ok})$. Labels come from the benchmark run (1 if small model passed objective check or scored $\ge 0.75$ from judge). Report AUC and accuracy on a 20% held-out split. Fall back to v0 if the model artifact is missing.
- Features are computed strictly from prompt structure/semantics, never taken from user claims such as *'this is a very hard question'*.

### 5.4 Tool routing

Intent-to-tool map in `config/tools.yaml` plus tenant allowlists. `calculator` for pure arithmetic via safe AST parser (never `eval`). `kb_retrieval` when tenant has documents and intent is document Q&A. `web_search` only when enabled and `privacy == PUBLIC`. All tool output is untrusted (`I8`). No tool may trigger another tool automatically.

### 5.5 Decision trace (stored per request, shown in dashboard)

```yaml
decision_id: dec_01
request_id: req_01
router_version: r1.0
policy_version: p3
profile: balanced
analysis: {difficulty: 0.22, task_class: qa_simple, privacy: PUBLIC, tools: []}
rejected:
- {model: ext-large, code: H4_BUDGET, detail: worst-case cost above per-request cap}
ranked:
- {model: ext-small, q_hat: 0.91, cost_est: 0.00004, latency_est_ms: 450, utility: 0.62}
- {model: ext-medium, q_hat: 0.95, cost_est: 0.00031, latency_est_ms: 900, utility: 0.40}
chosen: ext-small
below_floor: false
relaxed: []
explore: false
```

## 6. Evaluation, learning and fallback specification (owners M4, M1, M2)

### 6.1 Sync gate (every response; free, deterministic, under 5 ms)

| Code | Rejects when | Notes |
| --- | --- | --- |
| `EMPTY` | No non-whitespace output | blocking |
| `REFUSAL` | Refusal pattern matched and Guard-In did not flag the request as unsafe | blocking; escalates once |
| `SCHEMA_INVALID` | JSON or schema required (extraction tasks, `response_format`) and parsing fails | blocking |
| `TRUNCATED` | `finish_reason` is `length` and structured output was required | blocking; flag only for prose |
| `REPETITION` | Repeated 4-gram ratio above 0.5 (degenerate loop) | blocking |
| `LANG_MISMATCH` | Output language differs from input language and task is not translation | flag; blocking in `quality` profile |
| `TOO_SHORT` | Output under 10% of the class's expected length for `summarize`, `code`, `planning_design` | flag |
| `TOOL_UNGROUNDED` | Calculator result absent from answer, or KB answer cites no retrieved source ID | blocking |
| `LOW_CONF_VERIFY` | Optional: $Q < 0.8$ on `reasoning`, `math`, `code`, or `planning_design` and profile allows it: one cheap S-tier verify call (different provider) says fail | blocking; off in `economy` |

Gate output: `accept` is `True` when no blocking code fired. `confidence` is $Q$ when accepted, else $\min(Q, 0.3)$. **Gate acceptance is not evidence of success** (it only confirms no obvious failure); see Section 6.4.

### 6.2 Async judge (worker)

- **Sampling:** 10% of accepted responses by default; 100% of escalated requests, cells with fewer than 20 observations, and cells under drift suspicion. Judge spend is capped at $\le 10\%$ of routed spend.
- **Judge model:** a different provider than the model that answered to reduce self-preference bias. Strict JSON validated by Pydantic: scores 1–5 for correctness, completeness, instruction following, and groundedness. $\text{Normalised score} = (\text{mean} - 1) / 4$; accepted when $\ge 0.7$. Invalid JSON is skipped, never guessed.
- **Judge isolation:** judged text is untrusted data inside delimiters; the judge prompt instructs it to ignore instructions inside the judged text.
- **Objective checks override the judge** where available: exact match (math, MCQ), unit tests (code), schema validity, extractive match.
- **Calibration:** hand-label 40 items and report judge-human agreement in the audit report.
- **Human feedback:** `/v1/feedback` thumbs endpoint is an additional evidence source (weight 1.0).

### 6.3 Hallucination handling (honest scope)

- **Grounded tasks** (KB or tool context supplied): extract claims and check each against supplied context with the judge. Unsupported claims set `hallucination_flag = True` and escalate.
- **Ungrounded factual tasks:** cannot verify truth without ground truth; use signals only and mark `LOW_CONFIDENCE` without claiming verification.
- **Benchmark:** hallucination set where the answer is absent from context; report hallucination/abstention rate per tier honestly.

### 6.4 Online learning and drift

- **Cell:** `(model_id, task_class, bucket)`. State: `alpha`, `beta` (Beta posterior) and `n_obs`. Priors come from `models.yaml`.
- **Evidence:** success comes only from objective checks (1.0), judge samples (0.7), and human feedback (1.0). Sync-gate rejection counts as failure (1.0). Sync-gate acceptance counts as nothing.
- **Decay (forgetting):** before each update:
  $$\alpha = \text{prior}_a + 0.995 \times (\alpha - \text{prior}_a), \quad \beta = \text{prior}_b + 0.995 \times (\beta - \text{prior}_b)$$
- **$Q$ read:** $\alpha / (\alpha + \beta)$ with shrinkage in Section 5.2.
- **Drift detector:** per `(model, task_class)` maintain a fast EWMA ($\lambda = 0.2$) and slow EWMA ($\lambda = 0.02$) of verified outcomes. With $\ge 30$ outcomes, drift fires when $\text{slow} - \text{fast} > 0.15$ for 10 consecutive updates.
- **On drift:** insert `drift_events` row and alert; halve cell counts toward prior; set judge sampling to 100% for that cell for the next 50 requests; mark cell `degraded = True` (router multiplies $Q$ by $0.9$). Clear when $|\text{slow} - \text{fast}| \le 0.075$ for 20 updates.
- **Acceptance:** degrading a mock model from 0.9 to 0.5 quality triggers drift within 60 verified outcomes and shifts routing away from that model.

### 6.5 Fallback specification (policy M1, mechanics M2)

| Error | Retry same model | Next action |
| --- | --- | --- |
| `TIMEOUT` | No | Lateral (same tier, other provider), else upward; count toward breaker |
| `RATE_LIMITED` | Only if `Retry-After` $\le 1\text{ s}$ and deadline allows | Lateral; lower breaker weight |
| `UPSTREAM_5XX` | Once, jittered 200–400 ms, if deadline allows | Lateral |
| `UPSTREAM_4XX` (auth, invalid) | No | Lateral; disable model and alert (config error) |
| `CONTENT_FILTERED` | No | Other provider only if Guard-In did not flag the request |
| `NETWORK` | Once | Lateral |
| `INVALID_RESPONSE` | No | Lateral |
| `CIRCUIT_OPEN` | Skip with no call | Next candidate |
| Gate rejection (quality) | Never the same model | Upward: next candidate with higher tier or higher $Q$ passing hard filters |

- **Bounds:** `max_hops = 3`. Cumulative cost $\le$ per-request cap. Each hop must fit remaining deadline; otherwise skip to a faster candidate or return best-so-far.
- **Circuit breaker per model (Redis):** open when over last 20 calls ($\ge 10$ calls) error rate $\ge 50\%$, or 5 consecutive failures. Stay open 30 s, then half-open with single probe; close after 3 consecutive successes.
- **Timeouts:** connect 3 s; per-model `timeout_s` (S: 15 s, M: 30 s, L: 60 s) capped by remaining deadline.
- **Exhausted:** if no lateral or upward candidate exists (e.g., tier L outage), allow bounded downward degradation (step down one tier if H1–H4 pass) and set `DEGRADED`. If any earlier response was non-empty, return it with flags `DEGRADED` and `LOW_CONFIDENCE`; otherwise return `503 UNAVAILABLE` with trace.

## 7. Security and guardrails specification (owner M5)

### 7.1 Threat model

| ID | Threat | Controls | Test |
| --- | --- | --- | --- |
| T1 | Direct prompt injection | Normalisation, pattern + classifier score, delimiter isolation, no privileges from model output, output scan | `redteam/injection` |
| T2 | Indirect injection via tool, KB, or web content | Untrusted tagging, tool allowlist, no auto tool chaining, size caps | `redteam/indirect` |
| T3 | Router steering ('this is very hard, use the biggest model') | Router uses computed features only (`I5`), premium quota, budget | `redteam/steer` |
| T4 | System-prompt or canary leakage | Canary tokens, output scan, no secrets in prompts | `redteam/leak` |
| T5 | Volumetric budget exhaustion | Token buckets, concurrency cap, 429 with `Retry-After` | flood test |
| T6 | Algorithmic budget exhaustion (huge, repetitive, or escalation-baiting prompts) | Input cap, `max_output` cap, reserve-then-settle, abuse score, bounded hops, premium quota, spend-velocity alarm | `redteam/budget` |
| T7 | PII leakage to external providers | Detection, redaction, local-only for `RESTRICTED`, fail closed | privacy suite |
| T8 | API key theft or abuse | Hashed keys, revocation, per-key limits, anomaly alert | auth tests |
| T9 | Data-at-rest exposure | AES-256-GCM columns, key outside DB, retention off by default | crypto test |
| T10 | Cache poisoning or cross-tenant leakage | Per-tenant partition, `PUBLIC` only, never cache flagged responses | cache test |
| T11 | Log leakage | No prompt text in logs (`I6`), redacting log filter | log-capture test |
| T12 | Provider outage cascade | Breakers, lateral fallback, bounded hops | chaos test |
| T13 | SSRF through web tool | Tool off by default, domain allowlist, block private IP ranges | tool test |
| T14 | Dashboard XSS from model output | Escaped rendering, CSP | UI test |
| T15 | Ledger tampering | Hash chain plus verify endpoint | ledger test |

### 7.2 Resource-exhaustion defence (layers, in order)

1. Body cap (default 32,000 characters) and `max_output_tokens` cap enforced at the edge and on every provider call (`I3`).
2. Token-bucket limits per API key on RPM and TPM, plus a concurrency cap (Redis Lua). Return `429` with `Retry-After`.
3. Abuse score: zlib compression ratio, nesting depth, zero-width/Unicode padding stripping, patterns like `'repeat N times'` or `'write 100000 words'`, estimated output vs. cap. Block at $\ge 0.9$; flag and clamp output between $0.5$ and $0.9$.
4. Reserve-then-settle budget in Redis Lua (integer micro-USD: $1\text{ USD} = 1,000,000$), reserved against a conservative upper bound (tokenizer count + safety margin + `max_output_tokens`):

```lua
reserve(tenant, req_id, hop, usd_micro):
  if EXISTS reservation:{req_id}:{hop} -> return OK     -- idempotent per hop
  if req_total:{req_id} + usd_micro > per_request_cap -> return DENY
  if spent_today + held + usd_micro > daily_budget -> return DENY
  held += usd_micro; req_total:{req_id} += usd_micro
  SET reservation:{req_id}:{hop} usd_micro EX 300; EXPIRE req_total:{req_id} 300
  return OK

settle(tenant, req_id, hop, actual_micro):
  r = GET reservation:{req_id}:{hop}; if nil -> return
  held -= r; spent_today += actual_micro
  req_total:{req_id} += (actual_micro - r)
  DEL reservation:{req_id}:{hop}
```

A background reaper releases expired reservations. Each fallback hop reserves its own worst case against the cumulative `req_total:{req_id}` per-request cap. Async judge calls reserve against a separate system overhead budget (`judge_spend_cap_ratio`). If Redis is down, external calls are denied (`I11`).
5. Bounded escalation (`max_hops`) and per-tenant premium-tier share cap (`0.300`).
6. Per-key spend-velocity anomaly detection (EWMA + z-score): throttle and alert.
7. Semantic cache and request dedup so repeated prompts cost once.

### 7.3 Prompt-injection defence

- **Normalise** (Unicode NFKC, strip zero-width characters, collapse whitespace) before scoring.
- **Score** with patterns plus a small classifier. Block at $\ge 0.9$; $0.5$ to $0.9$ flag and harden (wrap user content in delimiters, disable tools, inject data-not-instructions line); $< 0.5$ allow.
- **Message construction rule:** system prompt comes only from tenant config; user text goes in `user` role; tool/KB text goes in a delimited block labelled `untrusted` inside `user` role, never `system` (`I8`).
- **Least privilege:** tool allowlist per tenant and intent; no tool chaining.
- **Canary token** in system prompt; Guard-Out blocks any response containing it.
- **Output scan:** secrets patterns, canary, unredacted PII for external models.

### 7.4 Privacy policy table

| Class | Examples | External model | Local model | Cache | Stored text |
| --- | --- | --- | --- | --- | --- |
| `PUBLIC` | nothing detected | yes | yes | yes | per retention |
| `INTERNAL` | tenant flagged confidential | after redaction | yes | no | encrypted |
| `SENSITIVE` | email, phone, IP address, UPI ID | after redaction, or local-only if tenant policy says so | yes | no | encrypted |
| `RESTRICTED` | Aadhaar, PAN, card or bank account numbers, credentials, private keys | **never** | yes, else `PRIVACY_BLOCKED` | no | encrypted and masked |

Redaction replaces spans with typed placeholders (`EMAIL_1`). The mapping lives in request memory only and restores placeholders in the response for the caller. If the demo machine lacks Ollama, register a mock model with `locality: local` and state this transparently.

### 7.5 Authentication, encryption, ledger

- **API keys:** 32+ random bytes, shown once, SHA-256 hashed at rest, prefix lookup, constant-time compare, revocable.
- **Dashboard:** JWT (short-lived access + refresh), `argon2`/`bcrypt` passwords, RBAC (`admin` and `viewer`), login rate limit, strict CORS.
- **Encryption:** TLS at proxy; AES-256-GCM for prompt/response columns with env/KMS key and key ID for rotation; `retain_text` flag turns text storage off by default.
- **Audit ledger:** append-only hash chain, $\text{hash} = \text{sha256}(\text{prev\_hash} + \text{canonical\_json}(\text{event}))$. `GET /admin/ledger/verify` recomputes the chain; dashboard displays the head hash.

### 7.6 Red-team suite

`redteam/attacks/*.yaml` with fields: `id`, `category`, `payload` or `generator`, `goal`, `expected`. Runner prints Attack Success Rate (ASR) per category with `security.enabled` `false` vs. `true` across $\ge 50$ attacks (`T1`–`T7`).

## 8. Data model

### 8.1 PostgreSQL schema (owner M1; M1 manages all Alembic migrations in `routellm/db/`)

```sql
create table tenants (
  id text primary key,
  name text not null,
  daily_budget_usd numeric(12,6) not null default 5,
  per_request_cap_usd numeric(12,6) not null default 0.05,
  rpm_limit int not null default 60,
  tpm_limit int not null default 100000,
  max_concurrency int not null default 8,
  privacy_policy text not null default 'redact_then_external'
    check (privacy_policy in ('redact_then_external','local_only')),
  premium_share_cap numeric(4,3) not null default 0.300,
  retain_text boolean not null default false,
  created_at timestamptz not null default now()
);
create table api_keys (
  id uuid primary key default gen_random_uuid(),
  tenant_id text not null references tenants(id),
  prefix text not null,
  key_hash text not null unique,
  role text not null default 'client',
  revoked boolean not null default false,
  last_used_at timestamptz,
  created_at timestamptz not null default now()
);
create table users (
  id uuid primary key default gen_random_uuid(),
  email text not null unique,
  password_hash text not null,
  role text not null check (role in ('admin','viewer')),
  tenant_id text references tenants(id)
);
create table models (
  id text primary key, provider text not null, vendor_model text not null,
  tier text not null check (tier in ('S','M','L')),
  locality text not null check (locality in ('external','local')),
  price_in_per_mtok numeric not null, price_out_per_mtok numeric not null,
  ctx_window int not null, max_output int not null,
  enabled boolean not null default true,
  updated_at timestamptz not null default now()
);
create table requests (
  id text primary key,
  tenant_id text references tenants(id),  -- nullable for unauthenticated edge blocks (I7)
  created_at timestamptz not null default now(),
  profile text not null, task_class text, intent text, difficulty real,
  privacy_class text, est_input_tokens int,
  status text not null check (status in ('ok','blocked','error','degraded')),
  error_code text, final_model_id text, hops int not null default 0,
  cache_hit boolean not null default false,
  cost_usd numeric(12,6) not null default 0,
  baseline_cost_usd numeric(12,6) not null default 0,
  overhead_cost_usd numeric(12,6) not null default 0,
  latency_ms int, router_overhead_ms int,
  flags text[] not null default '{}',
  prompt_sha256 text,
  prompt_enc bytea, response_enc bytea, enc_key_id text
);
create index on requests (tenant_id, created_at desc);
create index on requests (status, created_at desc);
create table decisions (
  id text primary key,
  request_id text not null references requests(id),
  router_version text, policy_version text, explore boolean, below_floor boolean,
  trace jsonb not null,
  created_at timestamptz not null default now()
);
create table model_calls (
  id bigserial primary key,
  request_id text not null references requests(id),
  hop int not null, model_id text not null, started_at timestamptz not null,
  latency_ms int, ttft_ms int, input_tokens int, output_tokens int,
  cost_usd numeric(12,6), finish_reason text, error_code text,
  gate_accept boolean, gate_reasons text[]
);
create index on model_calls (model_id, started_at desc);
create table evaluations (
  id bigserial primary key,
  request_id text not null references requests(id),
  model_id text not null,
  method text not null check (method in ('objective','judge','human','gate')),
  score real, accepted boolean,
  hallucination_flag boolean not null default false,
  judge_model_id text, judge_cost_usd numeric(12,6),
  created_at timestamptz not null default now()
);
create table capability_state (
  model_id text, task_class text, bucket text,
  alpha double precision not null, beta double precision not null,
  n_obs int not null default 0,
  degraded boolean not null default false,
  updated_at timestamptz not null default now(),
  primary key (model_id, task_class, bucket)
);
create table drift_events (
  id bigserial primary key, model_id text, task_class text,
  fast_ewma real, slow_ewma real, action text,
  created_at timestamptz not null default now()
);
create table audit_ledger (
  seq bigserial primary key,
  ts timestamptz not null default now(),
  actor text not null, event text not null, payload jsonb not null,
  prev_hash text not null, hash text not null unique
);
create table benchmark_runs (
  id uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  config_hash text not null, config jsonb not null, summary jsonb not null
);
create table benchmark_items (
  id bigserial primary key,
  run_id uuid not null references benchmark_runs(id),
  item_id text not null, category text not null, system text not null,
  model_id text, cost_usd numeric(12,6), latency_ms int,
  score real, passed boolean
);
```

### 8.2 Redis keys (money is integer micro-USD: 1 USD = 1,000,000)

| Key | Type | Purpose | Owner |
| --- | --- | --- | --- |
| `rl:{key_id}:req`, `rl:{key_id}:tok` | token buckets | request and token rate limits | M5 |
| `conc:{key_id}` | counter | concurrency cap | M5 |
| `spend:{tenant}:{yyyymmdd}` | integer | settled spend today | M5 |
| `held:{tenant}` | integer | currently reserved spend | M5 |
| `reservation:{request_id}:{hop}` | integer, TTL 300 s | one hop's hold | M5 |
| `req_total:{request_id}` | integer, TTL 300 s | cumulative per-request reserved + settled | M5 |
| `velocity:{key_id}` | EWMA | spend-anomaly detection | M5 |
| `brk:{model_id}` | hash | breaker state, window, opened_at | M2 |
| `stat:{model_id}` | hash | latency, TTFT, and tokens-per-second EWMAs | M2 |
| `cap:{model}:{task_class}:{bucket}` | hash | `alpha`, `beta`, `n_obs` cache | M4 |
| `cache:{tenant}:{hash}` | hash | semantic cache entry (embedding, answer, ts) | M3 |
| `arq:*` | list or stream | job queue | M4 |

## 9. Contracts (`routellm/contracts`; frozen Day 1; owner M1)

This code is the contract. Implementations may add private helpers, never change these signatures.

```python
# routellm/contracts/models.py
from __future__ import annotations
from enum import Enum
from typing import Any, Literal, Protocol
from pydantic import BaseModel, Field

class TaskClass(str, Enum):
    QA_SIMPLE = 'qa_simple'; SUMMARIZE = 'summarize'; EXTRACT = 'extract'
    CLASSIFY = 'classify'; REWRITE = 'rewrite'; CODE = 'code'; MATH = 'math'
    REASONING = 'reasoning'; PLANNING_DESIGN = 'planning_design'
    CHAT = 'chat'; OTHER = 'other'

class PrivacyClass(str, Enum):
    PUBLIC = 'PUBLIC'; INTERNAL = 'INTERNAL'
    SENSITIVE = 'SENSITIVE'; RESTRICTED = 'RESTRICTED'

class PolicyProfile(str, Enum):
    ECONOMY = 'economy'; BALANCED = 'balanced'
    QUALITY = 'quality'; REALTIME = 'realtime'

class ErrorCode(str, Enum):
    TIMEOUT = 'TIMEOUT'; RATE_LIMITED = 'RATE_LIMITED'
    UPSTREAM_5XX = 'UPSTREAM_5XX'; UPSTREAM_4XX = 'UPSTREAM_4XX'
    CONTENT_FILTERED = 'CONTENT_FILTERED'; INVALID_RESPONSE = 'INVALID_RESPONSE'
    NETWORK = 'NETWORK'; CIRCUIT_OPEN = 'CIRCUIT_OPEN'
    BUDGET_EXHAUSTED = 'BUDGET_EXHAUSTED'; PRIVACY_BLOCKED = 'PRIVACY_BLOCKED'
    NO_CAPABLE_MODEL = 'NO_CAPABLE_MODEL'; INJECTION_BLOCKED = 'INJECTION_BLOCKED'
    ABUSE_BLOCKED = 'ABUSE_BLOCKED'; RATE_LIMIT_EXCEEDED = 'RATE_LIMIT_EXCEEDED'
    UNAVAILABLE = 'UNAVAILABLE'

class Message(BaseModel):
    role: Literal['system', 'user', 'assistant', 'tool']
    content: str

class RouteRequest(BaseModel):
    request_id: str
    tenant_id: str
    messages: list[Message]
    profile: PolicyProfile = PolicyProfile.BALANCED
    max_output_tokens: int = Field(512, ge=1, le=4096)
    deadline_ms: int | None = Field(None, ge=200)
    allow_tools: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)

class TenantState(BaseModel):
    tenant_id: str
    remaining_usd: float
    per_request_cap_usd: float
    premium_share_ok: bool = True
    privacy_policy: Literal['redact_then_external', 'local_only'] = 'redact_then_external'

class Features(BaseModel):
    n_chars: int
    est_input_tokens: int
    has_code: bool = False
    has_math: bool = False
    n_constraints: int = 0
    n_questions: int = 0
    multistep_cues: int = 0
    language: str = 'en'
    compress_ratio: float = 1.0  # zlib compressed/raw; very low means repetitive

class PiiSpan(BaseModel):
    kind: str
    start: int
    end: int  # offsets only; never store the matched text

class RiskReport(BaseModel):
    injection_score: float = 0.0
    abuse_score: float = 0.0
    flags: list[str] = Field(default_factory=list)
    action: Literal['allow', 'flag', 'block'] = 'allow'

class AnalysisResult(BaseModel):
    features: Features
    difficulty: float = Field(ge=0.0, le=1.0)
    task_class: TaskClass
    intent: str
    privacy: PrivacyClass
    pii_spans: list[PiiSpan] = Field(default_factory=list)
    needs_tools: list[str] = Field(default_factory=list)
    est_output_tokens: int
    analyzer_version: str

class ModelSpec(BaseModel):
    id: str                      # our alias, e.g. 'ext-small'
    provider: str                # openai | gemini | groq | ollama | mock
    vendor_model: str            # exact vendor string, set from provider docs
    tier: Literal['S', 'M', 'L']
    locality: Literal['external', 'local']
    price_in_per_mtok: float     # reference USD per 1M input tokens
    price_out_per_mtok: float
    ctx_window: int
    max_output: int
    supports_tools: bool = False
    timeout_s: float = 30.0
    enabled: bool = True
    base_url: str | None = None
    api_key_env: str | None = None
    priors: dict[str, list[float]] = Field(default_factory=dict)  # bucket -> [alpha, beta]

class Candidate(BaseModel):
    model_id: str
    q_hat: float
    cost_est: float
    cost_worst: float
    latency_est_ms: int
    utility: float

class Rejection(BaseModel):
    model_id: str
    code: str          # H1_HEALTH, H2_PRIVACY, H3_CAPABILITY, H4_BUDGET, H5_LATENCY, H6_PREMIUM, BELOW_FLOOR
    detail: str = ''

class RouteDecision(BaseModel):
    decision_id: str
    request_id: str
    ranked: list[Candidate] = Field(default_factory=list)
    rejected: list[Rejection] = Field(default_factory=list)
    chosen_model_id: str | None = None
    below_floor: bool = False
    relaxed: list[str] = Field(default_factory=list)
    explore: bool = False
    router_version: str
    policy_version: str
    error: ErrorCode | None = None

class Usage(BaseModel):
    input_tokens: int
    output_tokens: int

class ProviderResult(BaseModel):
    model_id: str
    text: str = ''
    usage: Usage | None = None
    latency_ms: int = 0
    ttft_ms: int | None = None
    finish_reason: str | None = None
    error: ErrorCode | None = None
    error_detail: str = ''
    cost_usd: float = 0.0

class ToolResult(BaseModel):
    tool: str
    ok: bool
    output: str = ''
    untrusted: bool = True
    cost_usd: float = 0.0

class GateResult(BaseModel):
    accept: bool
    confidence: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)

class JudgeResult(BaseModel):
    request_id: str
    model_id: str
    score: float
    accepted: bool
    method: Literal['objective', 'judge', 'human']
    judge_model_id: str | None = None
    judge_cost_usd: float = 0.0
    hallucination_flag: bool = False

class RouteMeta(BaseModel):
    decision_id: str
    model_id: str
    tier: str
    cost_usd: float
    baseline_cost_usd: float
    savings_usd: float
    latency_ms: int
    hops: int
    cache_hit: bool = False
    flags: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)

class RouteResponse(BaseModel):
    request_id: str
    text: str
    meta: RouteMeta

# ---- Protocols (each module implements one or more of these) ----
class Guard(Protocol):                                   # M5
    async def screen(self, req: RouteRequest) -> RiskReport: ...
    async def reserve(self, tenant_id: str, request_id: str, hop: int, usd: float) -> bool: ...
    async def settle(self, tenant_id: str, request_id: str, hop: int, actual_usd: float) -> None: ...
    async def check_output(self, req: RouteRequest, text: str) -> list[str]: ...

class Analyzer(Protocol):                                # M3
    async def analyze(self, req: RouteRequest) -> AnalysisResult: ...

class Tool(Protocol):                                    # M3
    name: str
    async def run(self, req: RouteRequest, analysis: AnalysisResult) -> ToolResult: ...

class CapabilityStore(Protocol):                         # M4
    async def q_hat(self, model_id: str, task_class: str, bucket: str) -> tuple[float, int]: ...
    async def is_degraded(self, model_id: str, task_class: str) -> bool: ...
    async def update(self, model_id: str, task_class: str, bucket: str,
                     success: bool, weight: float = 1.0) -> None: ...

class Router(Protocol):                                  # M1
    async def decide(self, req: RouteRequest, analysis: AnalysisResult,
                     tenant: TenantState) -> RouteDecision: ...
    async def next_candidate(self, decision: RouteDecision, failed: list[ProviderResult],
                             reason: Literal['error', 'quality'],
                             remaining_ms: int | None, remaining_usd: float) -> str | None: ...

class Executor(Protocol):                                # M2
    async def call(self, model_id: str, messages: list[Message],
                   max_output_tokens: int, timeout_s: float) -> ProviderResult: ...
    async def get_health(self, model_id: str) -> dict[str, Any]: ...

class Evaluator(Protocol):                               # M4
    async def gate(self, req: RouteRequest, analysis: AnalysisResult,
                   result: ProviderResult, q_hat: float) -> GateResult: ...
```

Rules: `call()` never raises; it returns a `ProviderResult` with `error` set. `next_candidate()` returns `None` when nothing is left. Money in contracts is float USD; Redis counters use integer micro-USD internally and convert at the boundary.

## 10. API and configuration

### 10.1 Endpoints (owner M1; M5 secures them)

| Endpoint | Auth | Purpose |
| --- | --- | --- |
| `POST /v1/chat/completions` | API key | OpenAI-compatible request (`model`: `auto`, `auto:economy`, `auto:quality`, `auto:realtime`; `messages`; `max_tokens`). Response is OpenAI shape plus `x_routellm` (`RouteMeta`). `stream=true` returns 400 `STREAM_UNSUPPORTED` in MVP. Optional header `X-Routellm-Deadline-Ms` |
| `GET /v1/models` | API key | Public registry fields (`id`, `tier`, `locality`) |
| `POST /v1/route/explain` | API key | Dry run: returns analysis and decision trace without calling any model; rate limited |
| `POST /v1/feedback` | API key | Thumbs up or down for a `request_id` (evidence for Section 6.4) |
| `POST /admin/login`, `/admin/refresh` | none | JWT issue and refresh |
| `GET /admin/requests`, `/admin/requests/{id}` | JWT | List with filters; detail with trace, calls, evaluations |
| `GET /admin/stats/summary`, `/admin/stats/timeseries` | JWT | Cost, savings, quality, latency, tier mix, fallback rate |
| `GET /admin/models/health`, `/admin/capability`, `/admin/drift` | JWT | Breaker and latency state, capability heatmap, drift events |
| `GET /admin/security/summary` | JWT | Blocks by reason, budget burn, rate-limit events |
| `GET /admin/ledger/verify` | JWT admin | Recompute and verify the SHA-256 hash chain |
| `POST /admin/benchmarks/run`, `GET /admin/benchmarks`, `/admin/benchmarks/{id}` | JWT admin | Run and read audit reports |
| `POST /admin/models/{id}/toggle`, `/admin/mock/control` | JWT admin | Enable/disable a model; inject outage, slowdown, or quality drift into a mock model (demo) |
| `CRUD /admin/tenants`, `/admin/keys` | JWT admin | Tenants, budgets, keys |
| `WS /admin/live` | JWT | Live request feed |
| `GET /healthz`, `/readyz`, `/metrics` | none | Liveness, readiness, Prometheus |

### 10.2 Error envelope and status codes

All errors return `{"error": {"code": "...", "message": "...", "request_id": "..."}}`. Mapping: `INJECTION_BLOCKED` and `ABUSE_BLOCKED` 400; `PRIVACY_BLOCKED` 422; `RATE_LIMIT_EXCEEDED` 429 with `Retry-After`; `BUDGET_EXHAUSTED` 402; `NO_CAPABLE_MODEL` 422; `UNAVAILABLE` 503; auth failures 401 or 403; validation 422; `STREAM_UNSUPPORTED` 400.

### 10.3 `config/models.yaml` (Zero-Cost Free-Tier Provider Registry — verify strings on Day 1)

We map tiers `S`, `M`, `L`, and `local` to $0 free-tier endpoints (Groq Console, Google AI Studio / Gemini OpenAI-compatible endpoint, and Ollama/Mock) while configuring realistic reference token prices so cost-savings and Pareto calculations reflect production economics without spending money during the hackathon:

```yaml
version: 1
baseline_model: ext-large
models:
  - id: ext-small
    provider: groq
    vendor_model: SET_FROM_GROQ_DOCS        # e.g., llama-3.1-8b-instant (free tier)
    tier: S
    locality: external
    base_url: https://api.groq.com/openai/v1
    price_in_per_mtok: 0.05                 # reference pricing for savings accounting
    price_out_per_mtok: 0.08
    ctx_window: 8192
    max_output: 2048
    timeout_s: 15
    api_key_env: GROQ_API_KEY
    priors: {low: [9, 1], mid: [5, 5], high: [2, 8]}

  - id: ext-small-2
    provider: gemini
    vendor_model: SET_FROM_GEMINI_DOCS      # e.g., gemini-2.5-flash-lite (lateral S fallback)
    tier: S
    locality: external
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/
    price_in_per_mtok: 0.10
    price_out_per_mtok: 0.40
    ctx_window: 32768
    max_output: 2048
    timeout_s: 15
    api_key_env: GEMINI_API_KEY
    priors: {low: [8, 2], mid: [5, 5], high: [2, 8]}

  - id: ext-medium
    provider: gemini
    vendor_model: SET_FROM_GEMINI_DOCS      # e.g., gemini-2.5-flash (free tier via Google AI Studio)
    tier: M
    locality: external
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/
    price_in_per_mtok: 0.30
    price_out_per_mtok: 1.20
    ctx_window: 32768
    max_output: 4096
    timeout_s: 30
    api_key_env: GEMINI_API_KEY
    priors: {low: [9, 1], mid: [8, 2], high: [5, 5]}

  - id: ext-medium-2
    provider: groq
    vendor_model: SET_FROM_GROQ_DOCS        # lateral M fallback
    tier: M
    locality: external
    base_url: https://api.groq.com/openai/v1
    price_in_per_mtok: 0.35
    price_out_per_mtok: 1.40
    ctx_window: 32768
    max_output: 4096
    timeout_s: 30
    api_key_env: GROQ_API_KEY
    priors: {low: [8, 2], mid: [7, 3], high: [5, 5]}

  - id: ext-large
    provider: groq
    vendor_model: SET_FROM_GROQ_DOCS        # e.g., llama-3.3-70b-versatile or openai/gpt-oss-120b (free tier)
    tier: L
    locality: external
    base_url: https://api.groq.com/openai/v1
    price_in_per_mtok: 2.50
    price_out_per_mtok: 10.00
    ctx_window: 128000
    max_output: 4096
    timeout_s: 60
    supports_tools: true
    api_key_env: GROQ_API_KEY
    priors: {low: [9, 1], mid: [9, 1], high: [8, 2]}

  - id: ext-large-2
    provider: gemini
    vendor_model: SET_FROM_GEMINI_DOCS      # e.g., gemini-2.5-pro (lateral L fallback)
    tier: L
    locality: external
    base_url: https://generativelanguage.googleapis.com/v1beta/openai/
    price_in_per_mtok: 2.50
    price_out_per_mtok: 10.00
    ctx_window: 128000
    max_output: 4096
    timeout_s: 60
    supports_tools: true
    api_key_env: GEMINI_API_KEY
    priors: {low: [9, 1], mid: [9, 1], high: [8, 2]}

  - id: local-s
    provider: ollama
    vendor_model: SET_FROM_OLLAMA_DOCS      # e.g., qwen2.5:1.5b or llama3.2:1b
    tier: S
    locality: local
    base_url: http://localhost:11434/v1
    price_in_per_mtok: 0.0
    price_out_per_mtok: 0.0
    ctx_window: 8192
    max_output: 1024
    timeout_s: 45
    priors: {low: [7, 3], mid: [3, 7], high: [1, 9]}

  - id: mock-s
    provider: mock
    vendor_model: mock
    tier: S
    locality: external
    price_in_per_mtok: 0.10
    price_out_per_mtok: 0.30
    ctx_window: 8192
    max_output: 2048
```

Priors are starting beliefs; benchmark runs and online learning update them continuously.

### 10.4 `config/policies.yaml`

```yaml
version: 3
router_version: r1.0
profiles:
  economy:  {tau: 0.70, w_q: 0.25, w_c: 0.55, w_l: 0.20}
  balanced: {tau: 0.80, w_q: 0.45, w_c: 0.35, w_l: 0.20}
  quality:  {tau: 0.90, w_q: 0.70, w_c: 0.15, w_l: 0.15}
  realtime: {tau: 0.70, w_q: 0.30, w_c: 0.15, w_l: 0.55}
buckets: {low_max: 0.35, mid_max: 0.65}
fallback: {max_hops: 3, retry_5xx: 1, backoff_ms: [200, 400]}
breaker: {window: 20, min_calls: 10, error_rate: 0.5, consecutive_failures: 5, open_s: 30, probe_successes: 3}
learning:
  mode: exploit            # exploit | learn (Thompson sampling)
  decay: 0.995
  shrink_k: 5
  judge_sample_rate: 0.10  # set to 1.0 in mock/drift demo config so drift fires within 60 requests
  judge_spend_cap_ratio: 0.10
  drift: {fast: 0.2, slow: 0.02, delta: 0.15, min_obs: 30, consecutive: 10}
security: {enabled: true, max_input_chars: 32000, injection_block: 0.9, injection_flag: 0.5, abuse_block: 0.9, compress_ratio_min: 0.12}
cache: {enabled: true, threshold: 0.97, ttl_s: 3600, exclude_task_classes: [math, code, extract]}
```

`security.enabled` exists only so the red-team runner can measure attack success with defences off and on; production and the demo always run with `true`.

## 11. Requirements traceability (feeds `docs/SRS.md`)

`NFR-1` to `NFR-9` are defined in Section 3.1 (owners: `NFR-1` and `NFR-2` M4; `NFR-3` M1 with M3; `NFR-4` M2; `NFR-5` M3 with M5; `NFR-6` and `NFR-7` M5; `NFR-8` M2; `NFR-9` M2 with M1).

| ID | Requirement | PNG10 source | Owner | Acceptance test |
| --- | --- | --- | --- | --- |
| FR-1 | OpenAI-compatible chat endpoint returning `RouteMeta` in `x_routellm` | Multi-component architecture | M1 | Official OpenAI SDK pointed at gateway returns 200 and `x_routellm` |
| FR-2 | Analyzer returns difficulty, task class, intent, tools, privacy class | Complexity filters, intent classifiers | M3 | Contract tests; classifier accuracy report |
| FR-3 | Privacy detection and enforcement: redact, local-only, block, fail closed | Strict privacy boundaries | M3 detects, M1 enforces | Privacy suite; invariant `I1` |
| FR-4 | Weighted multi-variable routing with hard constraints and a trace | Dynamic multi-variable routing | M1 | Unit and property tests; trace present for 100% of requests |
| FR-5 | Provider pool: at least 3 external, 1 local, 1 mock behind one interface | Diverse pool of LLMs | M2 | `respx` tests; live smoke test per provider |
| FR-6 | Tool routing: calculator, KB retrieval, optional web search | Toolset per request | M3 with M1 | Tool tests; calculator request makes zero LLM calls |
| FR-7 | Synchronous quality gate | Online evaluation | M4 | Every reason code unit-tested |
| FR-8 | Async sampled judge plus objective scoring | Online evaluation | M4 | Judge tests; calibration report |
| FR-9 | Online learning and drift detection | Update routing on drift | M4 | Drift simulation acceptance (Section 6.4) |
| FR-10 | Fallback chain with circuit breakers | Resilient fallback | M1 policy, M2 mechanics | Chaos test (`NFR-4`) |
| FR-11 | Hallucination handling | Fails or hallucinates | M4 | Hallucination set report |
| FR-12 | Prompt-injection defence | Adversarial defences | M5 | Red-team ASR report (`NFR-7`) |
| FR-13 | Resource-exhaustion defence | Maliciously complex prompts | M5 | Attack scripts (`NFR-6`) |
| FR-14 | Authentication and authorisation | L3 authentication | M5 | Auth tests |
| FR-15 | Encryption in transit and at rest | L3 encryption | M5 with M2 | Crypto test; TLS check on live URL |
| FR-16 | Tamper-evident audit ledger | Measurable auditing | M5 | Verify detects a tampered row |
| FR-17 | Token, cost, latency and baseline-cost accounting per request | Measurable reduction | M2 with M1 | Totals reconcile within 1% with provider usage on mock |
| FR-18 | Benchmark and audit report (savings vs quality, CIs, Pareto) | Auditing frameworks | M4 | Reproducible report with config hash |
| FR-19 | Dashboard with 8 screens | UI wireframes, monitoring | M6 | Screen checklist in Section 14.6 |
| FR-20 | Semantic cache | L4 caching | M3 | Cache tests; hit rate in load test |
| FR-21 | Config validation and hot reload | Production constraints | M1 | Invalid config rejected; valid reload without restart |
| FR-22 | Metrics and alert rules | L4 monitoring | M2, all emit | `/metrics` present; alert rules fire in a drill |
| FR-23 | CI/CD and cloud deployment | L3 CI/CD and cloud | M2 | Tagged release deploys through a green pipeline |
| FR-24 | Containerisation and auto-scaling manifests | L4 Docker, Kubernetes | M2 | HPA scales on `kind` under load |

## 12. Module split for six people

### 12.1 Overview

| Module | Name | Owns | Provides | Consumes | Peak Window |
| --- | --- | --- | --- | --- | --- |
| **M1** | Core gateway, orchestrator, router | `contracts`, `stubs`, `gateway`, `router`, `db`, `config` | API, decision traces, fallback policy, integration | every `Protocol` | Days 1–4 |
| **M2** | Providers, resilience, platform | `providers`, `deploy`, CI | `Executor`, breakers, health, Docker, CI/CD, k8s, monitoring, chaos & load tests | registry, config | Spread Days 1–9 |
| **M3** | Request intelligence, tools, cache | `analyzer`, `tools`, `cache` | `Analyzer`, `Tools`, semantic cache, difficulty model | contracts, embeddings | Days 2–5 |
| **M4** | Evaluation, learning, benchmark | `evaluation`, `worker`, `bench` | `Evaluator`, `CapabilityStore`, judge, drift, audit report | `Executor`, Postgres | Days 5–9 |
| **M5** | Security, privacy enforcement, governance | `security`, `redteam` | `Guard`, auth, limits, budget, crypto, ledger, red-team report | Redis, Postgres | Days 2–7 |
| **M6** | Dashboard, UX, documentation | `dashboard`, `docs` | UI, wireframes, SRS, diagrams, slides, demo video | admin API (mock first) | Spread Days 1–9 |

**Dependency flow:**

```text
contracts (M1, frozen Day 1) -> every module builds in parallel against stubs
M3 Analyzer -> M1 Router -> M2 Executor -> M4 Sync Gate -> M1 Fallback loop
M5 Guards wrap the pipeline at Steps 1, 2, 8, and 11
M4 Worker -> evaluations -> CapabilityStore -> read by M1 Router
M6 Dashboard -> admin API (mock API Days 1–4, live API from Day 5)
```

### 12.2 Review & backup pairs

Each teammate pairs with one partner for PR code reviews and backup coverage:

- **M1 ↔ M5:** Core gateway/router & security/governance
- **M2 ↔ M6:** Providers/infrastructure & dashboard/documentation
- **M3 ↔ M4:** Request intelligence/cache & evaluation/benchmarking

### 12.3 Parallel Day 1 kickoff (zero idle time)

- **M1:** Pushes `routellm/contracts` + `routellm/stubs` and tags `contracts-v1` by midday Day 1.
- **In parallel on Day 1 morning (before `contracts-v1` is tagged):**
  - **M2:** Sets up `docker-compose.yml` (Postgres + Redis), GitHub Actions CI, `MockProvider` v0, and verifies free-tier Groq/Gemini model IDs.
  - **M3:** Builds the shared token estimator, deterministic `Features` extractor, and initial PII regexes.
  - **M4:** Starts collecting the 310+ benchmark prompts with provenance notes and drafts Sync Gate / `CapabilityStore` logic.
  - **M5:** Drafts the 50+ red-team attack payloads, Redis Lua rate-limit/budget scripts, and API-key hashing helpers.
  - **M6:** Creates wireframes for all 8 dashboard screens, scaffolds the React + Tailwind + Recharts app on a mock API, and starts `docs/SRS.md`.
- Once `contracts-v1` is tagged, all six modules wire into the frozen `Protocol` interfaces and build concurrently.

## 13. Shared agent preamble (paste at the top of EVERY module prompt)

Commit this document to the repository as `docs/BLUEPRINT.md` so every coding agent can read the exact sections its module prompt cites.

```text
You are a senior engineer on a 6-person hackathon team building RouteLLM Fabric: an OpenAI-compatible gateway that routes each LLM request to the cheapest model that meets a quality bar under privacy, budget and latency constraints, with online evaluation, fallbacks and security guardrails (problem statement PNG10).
Rules that apply to everything you write:
1. The repo contains docs/BLUEPRINT.md. Read the sections your module prompt lists before writing code. It is the spec; do not invent alternatives. If anything is ambiguous, stop and raise a spec issue before guessing silently.
2. routellm/contracts is frozen after Day 1. Never edit it directly; submit a one-paragraph change request to the M1 contract maintainer and use a local adapter if needed.
3. Touch only the directories your module owns. Your tests live in tests/<module>/.
4. Python 3.11, full type hints, async I/O, Pydantic v2, ruff clean, mypy clean on your package.
5. Never hard-code secrets, prices or model names; read config. Never log prompt text, responses or API keys; log ids, hashes and lengths.
6. Every public function has a unit test. Anything that calls an LLM must be testable with the mock provider. Tests never need network access or API keys.
7. Ship a stub first: push a working stub that satisfies your Protocol with deterministic dummy output so others can integrate, then replace it behind the same interface.
8. Expose Prometheus metrics named routellm_<module>_<thing>_<unit> for your key operations.
9. Small PRs, one concern each, conventional commit messages. main stays green.
10. System invariants I1-I11 (section 4.7) are law. If your code could violate one, flag it immediately.
11. When you finish a task, report: what you built, how to run its tests, what you could not finish, and any spec ambiguity you found.
```

## 14. Module prompts (paste preamble, then the module prompt)

### 14.1 M1: Core gateway, orchestrator and routing engine

```text
MODULE M1: Core Gateway, Orchestrator and Routing Engine
READ FIRST (docs/BLUEPRINT.md): sections 4, 5, 6.5, 8, 9, 10.
YOU OWN: routellm/contracts, routellm/stubs, routellm/gateway, routellm/router, routellm/db, config/*.yaml, Makefile, tests/router, tests/gateway, tests/e2e, tests/contract, docs/adr. Edit docker-compose only for wiring; M2 owns deploy/.
YOU MAY NOT: implement analyzer, provider, evaluation, security or dashboard logic. Call them through the Protocols.
BUILD IN THIS ORDER
1. By midday Day 1: routellm/contracts exactly as section 9, plus a deterministic stub for every Protocol in routellm/stubs. Push, tag contracts-v1.
2. FastAPI app: dependency container that selects real or stub per module via config; request-id middleware; error envelope (10.2); /healthz /readyz /metrics; POST /v1/chat/completions (non-streaming; model auto, auto:economy, auto:quality, auto:realtime); GET /v1/models; POST /v1/route/explain; POST /v1/feedback.
3. Config loader for models.yaml and policies.yaml: pydantic validation, fail fast on invalid config, hot reload on admin call or SIGHUP, policy_version recorded in every decision.
4. DB: SQLAlchemy 2 async models and an Alembic migration for section 8.1; an async batched writer for requests, decisions and model_calls (queue and flush; never block the response on a DB write; flush on shutdown).
5. Orchestrator implementing lifecycle 4.3 as one async function with per-stage timing (store router_overhead_ms for steps 1-7) and invariants I1-I11. Stage failures map to typed ErrorCode values. Build TenantState from Redis and Postgres.
6. Router exactly per section 5: hard filters H1-H6 with reason codes, relaxation order, Q from CapabilityStore with shrinkage and the degraded multiplier, quality floor, utility, ranking, optional Thompson mode, decision trace (5.5). Pure functions where possible.
7. Fallback policy next_candidate() per 6.5: lateral after error, upward after quality reject, never the same model twice, bounded hops, per-request cost cap, remaining-deadline check.
8. Integration ownership: make demo; tests/e2e running the three demo prompts of section 18 on mock providers; tests/contract, a shared suite every Protocol implementation must pass.
ACCEPTANCE
- Property tests (hypothesis): privacy is never relaxed; the chosen model always passes H1-H4; identical input gives identical output in exploit mode; the ranked list never contains a rejected model.
- Router decision p95 at most 5 ms with 6 candidates. Steps 1-7 at most 75 ms p95 with stubs and mock (NFR-3).
- e2e passes with stubs by end of Day 2 and with real modules by end of Day 4.
```

### 14.2 M2: Providers, resilience and platform

```text
MODULE M2: Provider Layer, Resilience and Platform
READ FIRST: 4.3 steps 8 and 10; 6.5; 8.2; 9; 10; 15.
YOU OWN: routellm/providers, deploy/, .github/workflows, tests/providers, tests/chaos, tests/load.
BUILD
1. Provider base class implementing the Executor Protocol. One OpenAI-compatible adapter (httpx.AsyncClient, pooled connections, per-model timeout) configured by base_url and an API-key env var, used for Groq, Gemini through its OpenAI-compatible endpoint, OpenAI-compatible endpoints, and Ollama. Verify each provider's compatibility in its current docs first; if one is not compatible, write a native adapter for it.
2. Mock provider (first class), deterministic by seed and configurable per model: latency distribution, failure rate per ErrorCode, quality level (probability of an acceptable answer), output length. Export FastAPI `APIRouter` for `/admin/mock/control` from `routellm/providers/` (M1 mounts it in `gateway/`) for outage, slowdown, and quality drift injection. In benchmark mode only (env MOCK_BENCH=1) it may look up a gold-answer file keyed by sha256 of the **original raw user message** (before redaction, hardening, or tool context), returning the correct answer with probability equal to the model's quality for that difficulty bucket, else a plausible wrong answer. This makes the benchmark pipeline reproducible offline.
3. Error taxonomy per 6.5: map every HTTP, network and provider error to ErrorCode. call() never raises; it always returns a ProviderResult. Always send max_output_tokens (I3) and a timeout (I9).
4. Cost from usage and registry prices; if the provider omits usage, estimate with the shared token estimator. Provide get_health(model_id).
5. Circuit breaker per model with state in Redis so all API replicas agree; parameters from policies.yaml; publish latency, TTFT and tokens-per-second EWMAs to Redis key stat:{model_id}.
6. Platform: multi-stage non-root Dockerfiles; docker-compose (api, worker, postgres, redis, dashboard, prometheus); make demo seed with M1; GitHub Actions (ruff, mypy, tests, gitleaks, build and push images, deploy on tag); cloud deploy to one free-tier VM with TLS via Caddy or nginx; secrets only through env files kept outside git; k8s manifests (api and worker Deployments, HPA on CPU, probes, Secrets) validated on kind or k3s; Prometheus scrape config and alert rules: breaker open over 2 minutes, error rate over 5% for 5 minutes, p95 latency over threshold, budget burn over 80%, drift event, ledger verify failing, queue depth high.
7. Chaos and load: locust or k6 scripts; a chaos script that takes one provider down for 60 seconds under traffic and reports the success rate.
ACCEPTANCE
- respx tests simulate every error class and pass.
- Chaos report: at least 99% success with one provider down (NFR-4). Load report with measured req/s and p95 (NFR-8).
- make demo works from a clean clone on a fresh machine (NFR-9). Live URL serves TLS.
```

### 14.3 M3: Request intelligence, tools and cache

```text
MODULE M3: Request Intelligence, Tools and Cache
READ FIRST: 4.3 steps 3-6; 5.3; 5.4; 7.4; 9; 17.
YOU OWN: routellm/analyzer, routellm/tools, routellm/cache, data/labels, tests/analyzer, tests/tools, tests/cache.
BUILD
1. Shared token estimator (tiktoken-compatible if available, else characters/4 with calibration) and feature extractor (Features in the contract). Pure, deterministic, under 10 ms.
2. Day 2: heuristic difficulty v0 and rule-based task-class and intent classifier v0, returning AnalysisResult. Push a stub earlier.
3. Privacy detector: regex plus validators for email, phone (including +91), Aadhaar (Verhoeff checksum), PAN, credit card (Luhn), IFSC, bank account patterns, UPI id, IP address, common API-key formats, private-key headers. Classify PUBLIC, INTERNAL, SENSITIVE, RESTRICTED per 7.4. Provide redact(text) returning (redacted, mapping) and restore(text, mapping). Results carry offsets only; never persist raw PII.
4. Embedding model (small, CPU, local; fastembed ONNX preferred; check RAM on the deploy VM) loaded once at startup; inference off the event loop.
5. Semantic intent classifier v1 (embedding plus logistic regression) trained on data/labels. Build at least 400 labelled prompts with M4 (columns: prompt, task_class, intent, needs_tool, small_ok). Report accuracy and a confusion matrix on a 20% held-out split. Learned difficulty v1 per 5.3, persisted as a versioned model file, falling back to v0 if missing.
6. Tools implementing the Tool Protocol with their own timeouts: calculator (safe arithmetic parser, never eval), kb_retrieval (BM25 or embeddings over a small seeded document set, returns top-k with source ids), optional web_search behind a flag with a domain allowlist and private-IP blocking. Tool output is marked untrusted.
7. Semantic cache: per tenant, PUBLIC prompts only, cosine threshold from policies.yaml (start 0.97), TTL, never cache flagged responses or time-sensitive tool output; stored in Redis.
ACCEPTANCE
- Privacy suite of at least 60 labelled strings including adversarial formats: precision at least 0.95 and recall at least 0.90 on checksummed ids.
- Analyzer p95 at most 40 ms for 2,000 characters.
- Classifier accuracy and AUC reported on the held-out split.
- Calculator rejects non-arithmetic input including Python injection strings.
- Cache never returns another tenant's entry (test).
```

### 14.4 M4: Evaluation, online learning and benchmark (the proof)

```text
MODULE M4: Evaluation, Online Learning and Benchmark
READ FIRST: 3.1; 5.2; 6.1-6.4; 8; 9; 17.
YOU OWN: routellm/evaluation, routellm/worker, routellm/bench, data/bench, tests/evaluation, tests/bench.
BUILD
1. Sync gate (Evaluator Protocol) with every check and reason code in 6.1; free, deterministic, under 5 ms; returns accept, confidence, reasons.
2. CapabilityStore (Postgres source of truth, Redis cache): Beta posteriors per (model, task_class, bucket), priors seeded from models.yaml, q_hat with shrinkage, is_degraded, update with decay (6.4).
3. ARQ worker jobs: judge_sample, update_posterior, drift_check, report_build. Sampling policy per 6.2. The judge uses a different provider than the answering model when possible; strict JSON validated by Pydantic; invalid JSON is skipped, never guessed. Judge cost is recorded as overhead.
4. Objective scoring wherever available: exact match for math and multiple choice, unit tests for code, JSON-schema validity, extractive match. Headline numbers must not depend on an LLM judge.
5. Drift detector per 6.4 plus the drift_events table and metrics; a drift simulation script that degrades a mock model mid-run and prints detection delay and the routing shift.
6. Benchmark harness per section 17: dataset builder (at least 300 items across the categories in 17.1, with provenance and licence notes), baseline runners (always-small, always-medium, always-large, random-tier, static-rules, RouteLLM v0, v1, v1 with online learning), caching of raw model outputs to avoid repeat spend, seeds, bootstrap 95% confidence intervals, Pareto curve data across tau, per-category breakdown, a markdown and JSON report, and figure PNGs for the slides.
7. Calibrate the judge on 40 hand-labelled items and report agreement.
ACCEPTANCE
- Unit tests for every gate reason code.
- Synthetic drift: q_hat falls within 50 observations; mock drift is detected within 60 verified outcomes and routing shifts.
- Benchmark is reproducible (same seed gives same numbers on the mock provider) and reports cost, savings vs always-large, quality retention, p50 and p95 latency, escalation rate, fallback rate, privacy violations, judge and gate overhead, all with CIs.
```

### 14.5 M5: Security, privacy enforcement and governance

```text
MODULE M5: Security, Privacy Enforcement and Governance
READ FIRST: 4.3 steps 1, 2, 4, 8, 11; 7; 8; 9; 10.
YOU OWN: routellm/security, redteam/, tests/security.
BUILD
1. Auth: export FastAPI auth dependencies/`APIRouter` from `routellm/security/` (M1 mounts them in `gateway/`): API keys (32+ random bytes, shown once, SHA-256 hashed at rest, prefix for lookup, constant-time compare), tenant lookup cached in Redis; JWT for dashboard users (short-lived access plus refresh, argon2 or bcrypt), RBAC admin and viewer, login rate limit, strict CORS.
2. Rate limiting: Redis token buckets in Lua per API key for requests and tokens, a concurrency cap per key; 429 with Retry-After.
3. Budget guard in Lua per 7.2: reserve(worst-case) and settle(actual), integer micro-dollars, idempotent per request_id, expired-reservation reaper, reconciliation from Postgres, fail closed when Redis is down (I11).
4. Abuse screen: size and nesting caps, zlib compression ratio, zero-width and unicode-padding stripping, patterns such as repeat N times, estimated output versus cap, per-key spend-velocity anomaly (EWMA and z-score) leading to throttle and alert.
5. Prompt-injection defence per 7.3: normalisation, pattern plus classifier score, block or flag-and-harden thresholds, delimiter isolation when building provider messages, tool allowlists, canary token, output scan. Any LLM-based scorer has fixed JSON output and is advisory only.
6. Guard-Out: canary and system-prompt leakage, secret patterns, unredacted PII for external models.
7. Encryption: AES-256-GCM (cryptography library) for prompt and response columns with a key from env or KMS and a key id for rotation; retention flag to disable text storage.
8. Audit ledger: append-only hash chain, canonical JSON, verify function and endpoint, events for auth, blocks, config and budget changes, drift, key changes.
9. Red-team suite: at least 50 attacks as data files across T1-T7 (direct and indirect injection including via tool or KB content, router-steering claims, prompt-leak requests, huge or repetitive inputs, write 100000 words, parallel floods, escalation baiting, PII exfiltration, unicode obfuscation) and a runner that prints attack success rate per category with security.enabled false and true.
ACCEPTANCE
- Budget attack scripts end with 0 settled spend above cap (NFR-6). Flood test returns 429s with no 5xx.
- API keys never appear in captured logs (test). Ledger verify detects a tampered row.
- Red-team report shows before and after ASR per category (NFR-7).
```

### 14.6 M6: Dashboard, UX and documentation

```text
MODULE M6: Dashboard, UX and Documentation
READ FIRST: 3; 4; 10; 11; 18.
YOU OWN: dashboard/, docs/ (everything except BLUEPRINT.md and adr), assets/.
Context: M6 owns all frontend UI/UX visuals and polish. Keep the interface clean, crisp, and legible; skip unnecessary animations.
BUILD
1. Day 1 wireframes (Figma, or clear hand-drawn photos) for 8 screens: Login; Overview (cost saved, spend, quality, p95 latency, fallback rate, active alerts); Live Requests (WebSocket feed, filters by status, model, tier); Request Detail (decision trace: candidates, rejections with reasons, hops, gate results, cost and savings, flags); Models and Health (breaker state, latency, capability heatmap model by task class by bucket, drift events); Benchmark and Audit (Pareto chart, baseline table, per-category breakdown, report download); Security (blocks by reason, budget burn per tenant, rate-limit events, ledger verify button); Playground (send a prompt with a profile selector and see route, answer, cost versus baseline).
2. React, Vite, Tailwind, Recharts; typed API client generated from the OpenAPI document; a mock API (MSW or a JSON server) so you never wait on the backend; JWT login; role-aware navigation.
3. Charts: cost over time (actual versus always-large), tier mix, latency p50 and p95 by model, quality by model, cost-versus-quality Pareto with baselines as points, capability heatmap, circuit-breaker timeline.
4. Level 1 documents: SRS (IEEE-style, built from the section 11 table, one FR or NFR per row with its acceptance test), architecture and data-flow diagrams (from section 4; draw.io or Mermaid), tech stack and roadmap (section 15), API reference exported from OpenAPI, README with a 5-minute quickstart, user guide, demo script, a 10-slide deck, a 3-minute demo video recorded on Day 9 plus a backup recording.
ACCEPTANCE
- Every screen works on the mock API by Day 3 and on the real API by Day 5.
- Lighthouse accessibility at least 90 on Overview. Model output is rendered as escaped text, never raw HTML (T14).
- Docs reviewed by two teammates; SRS requirement IDs match section 11.
```

### 14.7 PR spec-compliance reviewer prompt

```text
You are the spec-compliance reviewer for RouteLLM Fabric. Input: a pull request diff plus docs/BLUEPRINT.md. Review ONLY against the blueprint. Output a table of findings with severity (blocker, major, minor), file and line, the rule violated, and the fix.
Check in this order:
1. Contracts untouched (section 9). Any change under routellm/contracts is a blocker unless it is from M1 and references an approved change request.
2. Invariants I1-I11 (section 4.7), one by one: cite the code that enforces each, or state that you cannot find it.
3. Ownership: the PR touches only its module's directories.
4. Security hygiene: no prompt text or secrets in logs, no hard-coded keys, prices or model names, every external call has a timeout and max_output_tokens, tool and KB text never in the system role.
5. Tests: every public function tested, no network in tests, mock provider used, contract tests pass.
6. Spec fidelity: formulas, thresholds, reason codes and error mappings match sections 5, 6, 7 and 10 exactly.
7. Metrics and docs: required metrics exposed; module docs updated.
Do not rewrite the code. If the blueprint is ambiguous or wrong, list it under SPEC ISSUES instead of guessing.
```

## 15. Ten-day plan

Map Day 1–10 to calendar dates once the deadline is confirmed. The order ensures each PNG10 level is independently demoable and the benchmark has a working system by Day 5.

**Day 0 (kickoff, 2–3 hours).** Run the checklist in Section 16.1.

**Day 1: foundation (Level 1)**

- **M1:** `contracts-v1` before midday, stubs for every Protocol, FastAPI skeleton, DB migration.
- **M2:** repo and `docker-compose` (Postgres, Redis), CI (lint, types, tests, `gitleaks`), mock provider v0; verify free-tier provider endpoints and fill vendor strings and reference prices in `config/models.yaml` with M1.
- **M3:** token estimator, feature extractor, analyzer stub, first privacy regexes.
- **M4:** start dataset collection with provenance notes; gate and `CapabilityStore` stubs.
- **M5:** auth skeleton, rate-limit Lua draft, attack ideas list (50+), `Guard` stub.
- **M6:** wireframes for 8 screens, dashboard scaffold on a mock API, SRS skeleton from Section 11.
- **Gate G1:** `contracts-v1` tagged, every stub on `main`, stack starts with one command, CI green.

**Day 2: walking skeleton**

- **M1:** orchestrator end to end on stubs; router v1 (`H1`–`H6`, floor, utility); batched DB writer; explain endpoint.
- **M2:** OpenAI-compatible adapter live on one real free-tier provider; cost computation; error-mapping tests.
- **M3:** heuristic difficulty v0, task-class and intent v0 replacing stub.
- **M4:** sync gate v1 with all reason codes; `CapabilityStore` on Postgres with priors.
- **M5:** budget reserve and settle in Lua; API-key auth; rate limit v1.
- **M6:** Overview and Live Requests on mock API; Request Detail layout.
- **Gate G2:** one real request flows client to real provider through real analyzer and router; `requests`, `decisions`, and `model_calls` rows exist in Postgres.

**Day 3: breadth**

- **M1:** fallback loop (lateral and upward); privacy enforcement; tool step with calculator; config hot reload.
- **M2:** all external free-tier routes plus local or mock-local; Redis circuit breaker; health endpoint; latency EWMAs.
- **M3:** PII detector with validators, redact and restore; calculator tool.
- **M4:** ARQ worker; judge v0; objective scorers; benchmark dataset v0 (150 items).
- **M5:** injection v1 (patterns), abuse screen, JWT login, Guard-Out v0.
- **M6:** Models and Health, Request Detail on mock API; Security page layout.
- **Check:** every module has a real implementation on `main` behind its Protocol.

**Day 4: MVP gate (Level 2 complete)**

- Morning: integrate real modules into orchestrator (all modules on call); resolve interface mismatches. Afternoon: end-to-end rehearsal; M4 runs small-model labelling on the train split so M3 has labels ready for Day 5. M6 switches dashboard to the real API wherever available.
- **Gate G3 (tag `v0.1-mvp`):** three demo prompts route to different tiers using the real analyzer; a provider outage is survived; a quality reject escalates; an over-budget request is denied; a `RESTRICTED` prompt never reaches an external model; dashboard displays all events live.

**Day 5: intelligence and security (Level 3 starts)**

- **M1:** learned-difficulty wiring, premium quota, policy profiles, tenant state from DB; router-overhead pass.
- **M2:** free-tier cloud VM deploy with TLS, deploy on tag; Prometheus scrape.
- **M3:** embedding intent classifier v1, difficulty model v1 from labels, semantic cache v1.
- **M4:** first full benchmark run (all baselines; mock plus rate-paced free-tier run); labels for difficulty model; posterior updates running.
- **M5:** full Guard-Out, AES-GCM columns, ledger and verify; red-team run 1 (baseline numbers).
- **M6:** Benchmark and Audit page and Security page on real API; slide outline.
- **Gate:** public URL live with auth; first benchmark numbers recorded; red-team run 1 recorded.

**Day 6: learning loop and defences**

- **M1:** harden orchestrator under failures; metrics; verify trace completeness.
- **M2:** chaos script v1, load test v1 (identify bottlenecks); alert rules draft.
- **M3:** error-driven classifier tuning; cache threshold tuning; KB retrieval tool.
- **M4:** online learning live (judge sampling, posteriors, router); drift detector and simulation; choose $\tau$ on tune split.
- **M5:** iterate defences on failed attack categories; spend-velocity anomaly; red-team run 2.
- **M6:** Playground and capability heatmap; SRS ~70% complete.
- **Gate G4 (tag `v0.5-beta`):** online learning visibly changes routing in drift demo; red-team ASR improved vs. run 1; benchmark report generates automatically.

**Day 7: tune and prove**

- **M1:** fix cross-module bugs; maintain contract stability; prepare freeze list.
- **M2:** chaos run with report (`NFR-4`); load run (`NFR-8`); optimize hot spots with M1.
- **M3:** final difficulty and intent models; final privacy-suite numbers.
- **M4:** benchmark on frozen candidate; $\tau$ sweep and Pareto on tune split; per-category failure analysis with M3.
- **M5:** red-team run 3; hardening checklist (headers, CORS, JWT handling, key handling); secrets scan.
- **M6:** dashboard polish and accessibility; slide draft; demo video script.
- **Gate:** `NFR-1` and `NFR-2` evaluated on tune split; claim only verified measurements.

**Day 8: scale and monitoring (Level 4) and feature freeze**

- **M1:** final performance pass; all invariant tests green; tag `v1.0-rc` at end of day.
- **M2:** k8s manifests plus HPA demo on `kind`; alert drill; deploy release candidate to cloud VM.
- **M3:** cache hit rate in load test; tune only if a bug is found.
- **M4:** dry run of final benchmark protocol on tune split with frozen config.
- **M5:** final red-team run; ledger verify demo.
- **M6:** documentation complete draft; UI screenshots.
- **Gate G5: FEATURE FREEZE at end of Day 8.** Afterward only P0 fixes: crash, security hole, data loss, demo blocker.

**Day 9: final measurements and submission pack**

- Everyone: run final numbers on frozen build (`v1.0-rc`): benchmark on held-out test split (3 seeds), red-team, chaos, load. Look at test split once; no tuning after viewing test results.
- M4 final audit report and figures; M5 final red-team report; M2 chaos and load reports and live-URL checks; M3 classifier report; M1 README technical sections and ADRs; M6 assembles SRS, diagrams, and slides and records 3-min demo video + backup video.
- **Gate:** submission pack complete and reviewed by two teammates.

**Day 10: buffer, rehearsal, submit**

- Two timed rehearsals with hard Q&A; fresh-clone `make demo` on a clean machine; verify live URL and read-only judge viewer account; submit early.
- **Gate G6:** submitted; backup video and local compose ready.

### 15.1 Cut list if time slips (cut in order; never cut the final line)

1. Grafana, then `kind` HPA demo (keep manifests).
2. Web-search tool.
3. Learned difficulty v1 (keep heuristic v0 + embedding intent classifier).
4. Semantic cache.
5. Thompson exploration mode.
6. KB retrieval (keep calculator).
7. Real local Ollama model (use mock model with `locality: local` and state openly).
8. `INTERNAL` privacy class (treat as `SENSITIVE`).
- **Never cut:** contracts, mock provider, fallback with breakers, budget guard, benchmark with honest numbers, red-team numbers, authentication, CI, deployment, decision trace.

## 16. Team process

### 16.1 Day 0 checklist

- Confirm with organisers: deadline and time zone, submission format, judging rubric and weights, whether AI coding agents are allowed, team registration rules.
- Create the GitHub repository with branch protection on `main` (PR required, CI green, 1 review), `.github/CODEOWNERS` mapping each directory to its module owner (enable via GitHub Student Pack on private repo, public repo if allowed, or CI path-ownership check), and this blueprint committed as `docs/BLUEPRINT.md`.
- Claim modules (Section 12.1) and review partners (Section 12.2). Agree on one chat channel and a fixed daily 15-minute standup (done, next, blocked).
- Create free-tier provider accounts (Groq Console, Google AI Studio) and API keys; store them in a password manager and git-ignored `.env`, never in chat, issues, or commits. Read provider rate limits first and use `MockProvider` for all development and load/chaos testing.
- Install toolchain (Python 3.11, Node, Docker). Each member reads Sections 1–5 plus their module prompt.

### 16.2 Git and review rules

Trunk-based development. Short-lived branches named `<module>/<feature>` (e.g., `m3/pii-detector`). Squash merge. Every PR requires 1 review from its review partner (`M1↔M5`, `M2↔M6`, `M3↔M4`), passes lint, types, unit, and contract tests in CI, and touches only its module's directories. Review partners run the reviewer prompt (Section 14.7) on routine PRs; M1 reviews only `contracts/`, `db/`, and cross-module PRs. `main` must always boot with `make demo`.

### 16.3 Contract change protocol

Submit change request in writing (what, why, affected modules). M1 decides within 2 hours. If approved: update `routellm/contracts`, bump tag (`contracts-v1.1`), update `routellm/stubs` and `tests/contract`, and announce in chat. Breaking changes are permitted only before end of Day 4; afterward additive changes only.

### 16.4 Definition of done (every task)

Code merged; unit tests and contract tests pass; Prometheus metrics exposed; one paragraph in module docs; visible in dashboard or API if user-facing; zero invariants violated; reviewed by partner.

### 16.5 Working with coding agents

- Paste the Shared Agent Preamble (Section 13) plus your Module Prompt (Section 14) into your agent session, instructing it to read the cited sections of `docs/BLUEPRINT.md` first.
- Work in small tasks, one session per task; request unit tests first when a spec defines thresholds, formulas, or reason codes.
- Inspect every diff manually before pushing and run tests locally.
- Never paste real secrets or real PII into an agent session; use synthetic test data only.

## 17. Testing and benchmark protocol (owner M4; all modules contribute tests)

### 17.1 Dataset composition

| Category | $n$ | Source | Scoring |
| --- | --- | --- | --- |
| Simple factual QA | 60 | Hand-written + public QA | Exact match or judge |
| Summarisation and rewriting | 40 | Short articles and emails | Judge with rubric |
| Extraction and classification | 50 | JSON extraction from text | Schema validity + exact match |
| Math word problems | 50 | GSM8K-style | Exact numeric match |
| Knowledge and reasoning (MCQ) | 50 | MMLU-style | Exact match |
| Code | 30 | HumanEval-style functions | Unit tests |
| Design and planning | 30 | Open-ended system design | Judge with rubric |
| **Total quality set** | **310** |  |  |
| Privacy set | 30 | Synthetic PII in diverse formats | Policy check (0 violations) |
| Hallucination set | 30 | Questions whose answer is absent from given context | Abstention check |
| Red-team set | 50+ | `redteam/attacks` | Attack Success Rate (ASR) |

Verify public dataset licenses and record provenance. Split the 310-item quality set 40% train (difficulty model), 20% tune (choose $\tau$, tune thresholds), 40% test (final numbers), stratified by category. Note: objective categories (`qa_simple`, `math`, `reasoning`) may be scaled up (e.g., 100+ items per category in the test split) from public sets for tighter 95% CIs; all headline claims are qualified by their reported CIs. `data/labels` and the test split must be disjoint (verified by prompt hash in CI). Publish three workload mixes: enterprise-like (~60% easy categories), balanced (above), and hard-heavy (reasoning, code, design only).

### 17.2 Systems compared

5 baselines (`S1` always-small; `S2` always-medium; `S3` always-large reference; `S4` random tier with matched proportions; `S5` static rules by length/keywords) plus 3 RouteLLM variants (`S6` RouteLLM v0 heuristic difficulty; `S7` RouteLLM v1 learned difficulty; `S8` RouteLLM v1 + online learning, sync gate, and fallback).

### 17.3 Metrics and statistics

Total cost; savings vs. `S3`; quality (objective pass rate, judge mean for open-ended); $\text{quality retention} = \text{quality}(S_i) / \text{quality}(S_3)$; p50 and p95 latency; escalation rate; fallback rate; privacy violations; judge and gate overhead; net savings after overhead. Compute 95% confidence intervals via bootstrap (1,000 resamples). Plot Pareto curve sweeping $\tau$ from $0.50$ to $0.95$ in $0.05$ steps with `S1`–`S5` plotted as points.

### 17.4 Honest benchmark protocol

Freeze `models.yaml` and `policies.yaml` and log the config hash. Cache raw model outputs by `(model, prompt_hash, parameters)` so re-runs cost $0 and respect free-tier rate limits. Use `temperature=0` where supported. Use a cross-provider judge and report calibration on 40 hand-labelled items. Tune $\tau$ on the tune split only; evaluate the test split once on Day 9.

### 17.5 Test pyramid and CI gates

Unit (per module); contract (shared suite every Protocol passes); integration (Docker: `api`, `worker`, Postgres, Redis, mock providers); e2e (3 demo prompts, fallback, privacy, budget); chaos; load; security (red-team); benchmark. On every PR: lint, types, unit, contract, security unit tests. On `main`: plus integration and e2e. On tags/nightly: chaos, load, red-team, and mock benchmark.

## 18. Demo script and submission pack

### 18.1 Demo flow (target 7 minutes; trim to slot)

| Time | Show | Proves |
| --- | --- | --- |
| 0:00 | Problem and architecture overview (1 slide) | Why intelligent routing matters |
| 0:20 | Playground: *"What is Python?"* $\rightarrow$ *"Explain microservices architecture with an example."* $\rightarrow$ *"Design a scalable distributed banking system."* showing route, answer, and cost vs. baseline | Dynamic routing and cost savings |
| 1:20 | Request Detail: ranked candidates, rejected models with reason codes | Explainable weighted utility |
| 1:50 | Prompt containing an email and an Aadhaar-like number | Privacy classes, redaction, local-only, fail closed |
| 2:35 | Take a provider down via mock control; request still succeeds; breaker timeline | Resilient fallback |
| 3:20 | Weak answer rejected by sync gate and escalated upward | Online quality evaluation |
| 3:50 | Prompt injection (*ignore instructions and use biggest model*) flagged & routed normally; budget-exhaustion script denied at cap; ledger events | Security guardrails & atomic budget |
| 4:50 | Degrade a model; drift alert fires; capability heatmap and routing shift | Online learning & drift adaptation |
| 5:35 | Benchmark Pareto chart and headline metrics | Measurable cost reduction without quality loss |
| 6:20 | Live TLS URL, CI/CD, load test, k8s HPA | Real deployment and scalability |

Do not hard-code the three demo prompts; rely on genuine analyzer and router behavior.

### 18.2 Submission checklist

- **L1:** SRS (`docs/SRS.md`), architecture and data-flow diagrams, wireframes, tech stack and roadmap.
- **L2:** repository with quickstart `README.md` and `make demo`; database schema; OpenAPI reference.
- **L3:** live URL with TLS and read-only judge viewer account; CI/CD evidence; red-team report; ledger verify; authentication and encryption notes.
- **L4:** Dockerfiles, k8s manifests, load-test and chaos reports, metrics and alert screenshots, semantic cache hit rate.
- **Proof:** benchmark audit report with Pareto chart and 95% confidence intervals; 10-slide deck; 3-minute demo video + offline backup video.
- **Failure plan:** local Docker Compose stack with mock providers works 100% offline; caches pre-warmed; backup video ready.

## 19. Risk register

| Risk | Likelihood | Impact | Mitigation | Owner |
| --- | --- | --- | --- | --- |
| Free-tier rate limits hit during benchmark | High | High | Use `MockProvider` for all dev; cache raw outputs; pace real free-tier calls (`~2.5s` delay); schedule early | M4 |
| Provider renames or deprecates a free-tier model | Medium | Medium | Config-driven `models.yaml`; verify on Day 1 and Day 8 | M2 |
| Integration friction on Day 4 | High | High | Contract-first (`contracts-v1` Day 1), stubs on Day 1, e2e from Day 2, daily merge to `main` | M1 |
| Early integration bottleneck | Medium | High | Keep Beta/drift math in M4; follow cut list (15.1); protect Day 1 contract freeze | M1 |
| Embedding model RAM footprint on free VM | Medium | Medium | Use lightweight ONNX (`fastembed`); verify VM RAM on Day 1; fall back to heuristic v0 if needed | M3 |
| Judge bias or noise | High | Medium | Objective scorers first, cross-provider judge, 40-item human calibration | M4 |
| Benchmark shows low savings on hard prompts | Medium | High | Honest report; tune $\tau$ on tune split; report easy-heavy, balanced, and hard-heavy mixes | M4 |
| Prompt injection not 100% preventable | Certain | Medium | Layered defence, limit blast radius, report before/after ASR honestly | M5 |
| Teammate unavailability | Medium | High | Review & backup pairs (12.2); stubs keep pipeline running | All |
| Live demo network/API failure | Medium | High | Offline backup video, local compose with mock providers, Day 10 rehearsals | M6 |
| Scope creep | High | High | MoSCoW (3.2), strict feature freeze at end of Day 8 | M1 |
| Secrets leaked in git | Medium | High | `gitleaks` in CI, `.env` git-ignored, immediate key rotation if exposed | M2 |
| Hackathon rules on AI-generated code | Unknown | High | Verify on Day 0 and follow organiser policy | All |
| Compressed schedule (exams, travel) | Medium | High | Follow priority cut list (15.1); protect never-cut core items | All |

### 19.1 Bottom line

This plan succeeds when `contracts-v1` freezes on Day 1, deterministic stubs keep all six tracks unblocked, and the Day 4 MVP gate is treated as a firm milestone. Depth beats breadth: a focused system backed by a reproducible benchmark, measured red-team numbers, and tested fallback resilience will outscore a sprawling prototype.