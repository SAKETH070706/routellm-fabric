"""Add api_keys.prefix index, audit_ledger.tenant_id, and ledger immutability trigger."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_security_indexes_and_ledger"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_api_keys_prefix", "api_keys", ["prefix"])

    op.add_column("audit_ledger", sa.Column("tenant_id", sa.Text(), nullable=True))
    op.create_index("ix_audit_ledger_tenant_ts", "audit_ledger", ["tenant_id", "ts"])

    op.execute(
        """
        CREATE OR REPLACE FUNCTION routellm_audit_ledger_immutable()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_ledger is append-only; UPDATE and DELETE are forbidden';
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_ledger_immutable
        BEFORE UPDATE OR DELETE ON audit_ledger
        FOR EACH ROW
        EXECUTE FUNCTION routellm_audit_ledger_immutable();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_ledger_immutable ON audit_ledger;")
    op.execute("DROP FUNCTION IF EXISTS routellm_audit_ledger_immutable();")
    op.drop_index("ix_audit_ledger_tenant_ts", table_name="audit_ledger")
    op.drop_column("audit_ledger", "tenant_id")
    op.drop_index("ix_api_keys_prefix", table_name="api_keys")
