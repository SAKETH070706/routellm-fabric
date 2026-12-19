# Multi-stage non-root Dockerfile for RouteLLM Fabric (API & Worker)
FROM python:3.11-slim AS builder

WORKDIR /build
RUN pip install --no-cache-dir --upgrade pip
COPY pyproject.toml ./
COPY routellm ./routellm
COPY config ./config
RUN pip wheel --no-cache-dir --wheel-dir /wheels .

FROM python:3.11-slim AS runtime

RUN groupadd --gid 10001 routellm && useradd --uid 10001 --gid 10001 --create-home routellm
WORKDIR /app

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels /wheels/*.whl && rm -rf /wheels

COPY config ./config
COPY alembic.ini ./
COPY data ./data
COPY routellm ./routellm

USER routellm
EXPOSE 8000

CMD ["uvicorn", "routellm.gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
