"""Add observability correlation and cost columns to decisions.

Revision ID: 002_observability_columns
Revises: 001_initial_schema
Create Date: 2026-12-21
"""

from __future__ import annotations

from alembic import op

revision = "002_observability_columns"
down_revision = "001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute("ALTER TABLE decisions ADD COLUMN IF NOT EXISTS request_id TEXT;")
    op.execute("ALTER TABLE decisions ADD COLUMN IF NOT EXISTS trace_id TEXT;")
    op.execute("ALTER TABLE decisions ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION;")
    # Build partial indexes concurrently outside the ALTER TABLE transaction to avoid blocking reads/writes.
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_decisions_tenant_request_id "
            "ON decisions (tenant_id, request_id) WHERE request_id IS NOT NULL;"
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_decisions_tenant_trace_id "
            "ON decisions (tenant_id, trace_id) WHERE trace_id IS NOT NULL;"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_decisions_tenant_trace_id;")
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_decisions_tenant_request_id;")
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute("ALTER TABLE decisions DROP COLUMN IF EXISTS cost_usd;")
    op.execute("ALTER TABLE decisions DROP COLUMN IF EXISTS trace_id;")
    op.execute("ALTER TABLE decisions DROP COLUMN IF EXISTS request_id;")
