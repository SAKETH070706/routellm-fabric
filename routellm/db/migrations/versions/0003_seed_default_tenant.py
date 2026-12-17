"""Seed tenant_default so freshly migrated DBs support unauthenticated dev/smoke tests."""

from __future__ import annotations

from alembic import op

revision = "0003_seed_default_tenant"
down_revision = "0002_security_indexes_and_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO tenants (id, name)
        VALUES ('tenant_default', 'Default Dev Tenant')
        ON CONFLICT (id) DO NOTHING;
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM tenants WHERE id = 'tenant_default';")
