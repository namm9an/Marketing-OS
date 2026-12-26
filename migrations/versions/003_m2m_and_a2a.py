"""Add multi-tenant M2M API keys and durable A2A task tables.

Revision ID: 003_m2m_and_a2a
Revises: 002_observability_columns
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "003_m2m_and_a2a"
down_revision = "002_observability_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Brand-new empty tables and their indexes are created atomically inside one lock-bounded tx.
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS m2m_api_keys (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL DEFAULT 'default' REFERENCES tenants(id) ON DELETE RESTRICT,
            name TEXT NOT NULL,
            key_prefix TEXT NOT NULL,
            key_hash TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'cmo_reviewer', 'admin')),
            scopes_json JSONB NOT NULL DEFAULT '["read"]'::jsonb,
            daily_limit INTEGER NOT NULL DEFAULT 100 CHECK (daily_limit >= 1),
            burst_limit INTEGER NOT NULL DEFAULT 60 CHECK (burst_limit >= 1),
            created_by TEXT,
            created_by_user_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at DOUBLE PRECISION,
            revoked_at DOUBLE PRECISION,
            last_used_at DOUBLE PRECISION
        );
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS a2a_tasks (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL DEFAULT 'default' REFERENCES tenants(id) ON DELETE RESTRICT,
            context_id TEXT NOT NULL,
            skill_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK (
                state IN ('submitted', 'working', 'input-required', 'completed', 'canceled', 'failed')
            ),
            created_by TEXT,
            created_by_user_id TEXT,
            checkpoint_thread_id TEXT,
            decision_id TEXT,
            status_message_json JSONB,
            artifacts_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            history_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_m2m_keys_tenant "
        "ON m2m_api_keys (tenant_id, created_at DESC);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_created "
        "ON a2a_tasks (tenant_id, created_at DESC);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_a2a_tasks_tenant_state "
        "ON a2a_tasks (tenant_id, state);"
    )
    with op.get_context().autocommit_block():
        # Existing quota_ip_actions table: build pruning index concurrently without blocking writes.
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_quota_ip_actions_day "
            "ON quota_ip_actions (quota_day);"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_quota_ip_actions_day;")
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute("DROP TABLE IF EXISTS a2a_tasks;")
    op.execute("DROP TABLE IF EXISTS m2m_api_keys;")
