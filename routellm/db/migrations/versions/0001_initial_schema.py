"""Initial RouteLLM Fabric schema (Section 8.1 of docs/BLUEPRINT.md)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("daily_budget_usd", sa.Numeric(12, 6), nullable=False, server_default="5"),
        sa.Column("per_request_cap_usd", sa.Numeric(12, 6), nullable=False, server_default="0.05"),
        sa.Column("rpm_limit", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("tpm_limit", sa.Integer(), nullable=False, server_default="100000"),
        sa.Column("max_concurrency", sa.Integer(), nullable=False, server_default="8"),
        sa.Column(
            "privacy_policy",
            sa.Text(),
            nullable=False,
            server_default="redact_then_external",
        ),
        sa.Column("premium_share_cap", sa.Numeric(4, 3), nullable=False, server_default="0.300"),
        sa.Column("retain_text", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "privacy_policy in ('redact_then_external','local_only')",
            name="ck_tenants_privacy_policy",
        ),
    )

    op.create_table(
        "api_keys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", sa.Text(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("role", sa.Text(), nullable=False, server_default="client"),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.Text(), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), sa.ForeignKey("tenants.id"), nullable=True),
        sa.CheckConstraint("role in ('admin','viewer')", name="ck_users_role"),
    )

    op.create_table(
        "models",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("vendor_model", sa.Text(), nullable=False),
        sa.Column("tier", sa.Text(), nullable=False),
        sa.Column("locality", sa.Text(), nullable=False),
        sa.Column("price_in_per_mtok", sa.Numeric(), nullable=False),
        sa.Column("price_out_per_mtok", sa.Numeric(), nullable=False),
        sa.Column("ctx_window", sa.Integer(), nullable=False),
        sa.Column("max_output", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("tier in ('S','M','L')", name="ck_models_tier"),
        sa.CheckConstraint("locality in ('external','local')", name="ck_models_locality"),
    )

    op.create_table(
        "requests",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("tenant_id", sa.Text(), sa.ForeignKey("tenants.id"), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("profile", sa.Text(), nullable=False),
        sa.Column("task_class", sa.Text(), nullable=True),
        sa.Column("intent", sa.Text(), nullable=True),
        sa.Column("difficulty", sa.Float(), nullable=True),
        sa.Column("privacy_class", sa.Text(), nullable=True),
        sa.Column("est_input_tokens", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("final_model_id", sa.Text(), nullable=True),
        sa.Column("hops", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cache_hit", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("baseline_cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("overhead_cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("router_overhead_ms", sa.Integer(), nullable=True),
        sa.Column("flags", postgresql.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        sa.Column("prompt_sha256", sa.Text(), nullable=True),
        sa.Column("prompt_enc", sa.LargeBinary(), nullable=True),
        sa.Column("response_enc", sa.LargeBinary(), nullable=True),
        sa.Column("enc_key_id", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status in ('ok','blocked','error','degraded')", name="ck_requests_status"
        ),
    )
    op.create_index("ix_requests_tenant_created", "requests", ["tenant_id", "created_at"])
    op.create_index("ix_requests_status_created", "requests", ["status", "created_at"])

    op.create_table(
        "decisions",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("request_id", sa.Text(), sa.ForeignKey("requests.id"), nullable=False),
        sa.Column("router_version", sa.Text(), nullable=True),
        sa.Column("policy_version", sa.Text(), nullable=True),
        sa.Column("explore", sa.Boolean(), nullable=True),
        sa.Column("below_floor", sa.Boolean(), nullable=True),
        sa.Column("trace", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "model_calls",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("request_id", sa.Text(), sa.ForeignKey("requests.id"), nullable=False),
        sa.Column("hop", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("ttft_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("finish_reason", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("gate_accept", sa.Boolean(), nullable=True),
        sa.Column("gate_reasons", postgresql.ARRAY(sa.Text()), nullable=True),
    )
    op.create_index("ix_model_calls_model_started", "model_calls", ["model_id", "started_at"])

    op.create_table(
        "evaluations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("request_id", sa.Text(), sa.ForeignKey("requests.id"), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=False),
        sa.Column("method", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("accepted", sa.Boolean(), nullable=True),
        sa.Column(
            "hallucination_flag", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("judge_model_id", sa.Text(), nullable=True),
        sa.Column("judge_cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "method in ('objective','judge','human','gate')", name="ck_evaluations_method"
        ),
    )

    op.create_table(
        "capability_state",
        sa.Column("model_id", sa.Text(), primary_key=True),
        sa.Column("task_class", sa.Text(), primary_key=True),
        sa.Column("bucket", sa.Text(), primary_key=True),
        sa.Column("alpha", sa.Float(), nullable=False),
        sa.Column("beta", sa.Float(), nullable=False),
        sa.Column("n_obs", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("degraded", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "drift_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("task_class", sa.Text(), nullable=True),
        sa.Column("fast_ewma", sa.Float(), nullable=True),
        sa.Column("slow_ewma", sa.Float(), nullable=True),
        sa.Column("action", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "audit_ledger",
        sa.Column("seq", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("prev_hash", sa.Text(), nullable=False),
        sa.Column("hash", sa.Text(), nullable=False, unique=True),
    )

    op.create_table(
        "benchmark_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("config_hash", sa.Text(), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.Column("summary", postgresql.JSONB(), nullable=False),
    )

    op.create_table(
        "benchmark_items",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("benchmark_runs.id"),
            nullable=False,
        ),
        sa.Column("item_id", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("system", sa.Text(), nullable=False),
        sa.Column("model_id", sa.Text(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("passed", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("benchmark_items")
    op.drop_table("benchmark_runs")
    op.drop_table("audit_ledger")
    op.drop_table("drift_events")
    op.drop_table("capability_state")
    op.drop_table("evaluations")
    op.drop_index("ix_model_calls_model_started", table_name="model_calls")
    op.drop_table("model_calls")
    op.drop_table("decisions")
    op.drop_index("ix_requests_status_created", table_name="requests")
    op.drop_index("ix_requests_tenant_created", table_name="requests")
    op.drop_table("requests")
    op.drop_table("models")
    op.drop_table("users")
    op.drop_table("api_keys")
    op.drop_table("tenants")
