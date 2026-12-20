# RouteLLM Fabric

RouteLLM Fabric is an OpenAI-compatible gateway that routes prompts to configured language models. It analyzes requests, applies privacy and policy checks, and selects eligible models using estimated quality, cost, and latency.

The gateway returns the model’s answer along with routing metadata so callers can inspect the selected model, cost, latency, and fallback behavior.

## What it does

- Routes requests through Economy, Balanced, Quality, and Realtime policy profiles
- Analyzes task type, difficulty, privacy, and tool needs
- Filters models by health, privacy, capability, budget, and latency constraints
- Supports bounded retries and fallback when a model call fails or a response fails configured checks
- Provides a React dashboard with a Playground and observability views
- Includes PostgreSQL, Redis, and Prometheus support for the full Docker Compose stack

## Architecture

```text
Application
    |
    v
RouteLLM API
    |
    +--> Request analysis and privacy checks
    |
    +--> Policy router
    |
    +--> Configured model provider
    |
    +--> Response checks and bounded fallback
    |
    v
Answer + routing metadata

Dashboard ---> RouteLLM API
                    |
                    +--> PostgreSQL
                    +--> Redis
                    +--> Prometheus metrics
```

## Requirements

For the Docker Compose setup:

- Docker Desktop or Docker Engine with Docker Compose
- Provider API key for at least one configured external model

For local development without Docker:

- Python 3.11+
- Node.js and npm
- PostgreSQL and Redis for features that depend on those services

## Configure provider keys

Create a `.env` file in the repository root. Add the keys for providers configured in `config/models.yaml`.

```dotenv
GROQ_API_KEY=your_groq_api_key
GEMINI_API_KEY=your_gemini_api_key
OPENAI_API_KEY=your_openai_api_key
```

Keep `.env` private. Do not commit API keys to Git.

## Run with Docker Compose

From the repository root:

```bash
docker compose -f deploy/docker-compose.yml up --build
```

Apply the database migrations in a second terminal:

```bash
docker compose -f deploy/docker-compose.yml exec api alembic upgrade head
```

Then open:

- Dashboard: `http://localhost:5173`
- API health: `http://localhost:8000/healthz`
- API documentation: `http://localhost:8000/docs`
- Prometheus: `http://localhost:9090`

The Compose dashboard uses Vite’s development server. Use a production dashboard build and production secrets before exposing a deployment publicly.

## Run the API locally

Create and activate a virtual environment, then install the project:

```bash
python -m venv .venv
```

On Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

On macOS or Linux:

```bash
source .venv/bin/activate
python -m pip install -e ".[dev]"
```

Set provider keys in the environment or in a root `.env` file. Then start the API:

```bash
python -m uvicorn routellm.gateway.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000/docs` for the interactive API reference.

On memory-constrained Windows machines, limiting numerical-library thread counts can help:

```powershell
$env:OPENBLAS_NUM_THREADS = "1"
$env:OMP_NUM_THREADS = "1"
$env:MKL_NUM_THREADS = "1"
```

## Run the dashboard locally

In another terminal:

```bash
cd dashboard
npm ci
```

On Windows PowerShell:

```powershell
$env:VITE_API_BASE_URL = "http://127.0.0.1:8000"
npm run dev
```

On macOS or Linux:

```bash
VITE_API_BASE_URL=http://127.0.0.1:8000 npm run dev
```

Open `http://localhost:5173`.

## Send a chat completion

The gateway accepts an OpenAI-compatible chat completion request:

```bash
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "model": "auto:balanced",
    "messages": [
      {"role": "user", "content": "Explain what Java is in two sentences."}
    ],
    "max_tokens": 256,
    "stream": false
  }'
```

The response includes a standard completion choice and an `x_routellm` object containing routing metadata.

Available policy model names include:

- `auto:economy`
- `auto:balanced`
- `auto:quality`
- `auto:realtime`

## Main API endpoints

| Endpoint | Purpose |
|---|---|
| `GET /healthz` | Liveness check |
| `GET /readyz` | Readiness check |
| `GET /metrics` | Prometheus metrics |
| `GET /v1/models` | List configured models |
| `POST /v1/chat/completions` | Route a prompt and return a completion |
| `POST /v1/route/explain` | Analyze and explain a routing decision without calling a model |
| `POST /v1/feedback` | Submit thumbs-up or thumbs-down feedback |

Authentication behavior depends on the gateway configuration. Configure and verify authentication before exposing the API to external users.

## Project structure

```text
config/                 Model and routing policy configuration
dashboard/              React, TypeScript, and Vite dashboard
deploy/                 Dockerfile and Docker Compose configuration
docs/                   Architecture and project specifications
routellm/analyzer/       Prompt analysis, intent, difficulty, and privacy
routellm/cache/          Exact and semantic cache components
routellm/evaluation/     Response checks, scoring, and capability estimates
routellm/gateway/        FastAPI application and request orchestration
routellm/providers/      Model provider execution and circuit breakers
routellm/router/         Candidate filtering and policy utility scoring
routellm/security/       Authentication, privacy, budgets, and audit components
routellm/tools/          Calculator, knowledge search, and web search tools
tests/                   Unit, integration, security, and end-to-end tests
```

## Development checks

Run the Python checks from the repository root:

```bash
ruff check routellm tests
mypy routellm
pytest -q
```

Run the dashboard checks from `dashboard/`:

```bash
npm run lint
npm run build
```

## Routing and evaluation notes

The router first applies hard eligibility filters. It then ranks eligible candidates with profile-specific weights for estimated quality, cost, and latency. When a response fails a configured blocking check, the gateway may try another eligible model within the configured fallback and budget limits.

The project includes synchronous response checks and evaluation components for objective scoring and judge-based scoring. Check the gateway and worker wiring before presenting background judge sampling or user-feedback-driven learning as active in a particular deployment.

## License

Add the project’s chosen license here before distributing the repository.
