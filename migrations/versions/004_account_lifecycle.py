"""Add account lifecycle columns, password reset tokens, and recovery codes.

Revision ID: 004_account_lifecycle
Revises: 003_m2m_and_a2a
Create Date: 2026-12-26
"""

from __future__ import annotations

from alembic import op

revision = "004_account_lifecycle"
down_revision = "003_m2m_and_a2a"
branch_labels = None
depends_on = None


def _run_concurrent_index(create_sql: str, index_name: str, *, drop_first: bool = False) -> None:
    """Run CONCURRENTLY index DDL outside a tx with bounded lock/statement timeouts and invalid-index recovery."""
    conn = op.get_bind()
    with op.get_context().autocommit_block():
        op.execute("SET lock_timeout = '5s';")
        op.execute("SET statement_timeout = '30s';")
        try:
            if drop_first:
                op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name};")
            else:
                if not op.get_context().as_sql:
                    invalid_row = conn.exec_driver_sql(
                        "SELECT 1 FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "JOIN pg_index i ON i.indexrelid = c.oid "
                        "WHERE n.nspname = current_schema() AND c.relname = %s AND NOT i.indisvalid LIMIT 1",
                        (index_name,),
                    ).fetchone()
                    if invalid_row is not None:
                        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {index_name};")
                op.execute(create_sql)
        finally:
            op.execute("RESET statement_timeout;")
            op.execute("RESET lock_timeout;")


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email TEXT;")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMPTZ;")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            token_prefix TEXT NOT NULL,
            token_hash TEXT NOT NULL UNIQUE,
            created_by TEXT,
            created_by_user_id TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at DOUBLE PRECISION NOT NULL,
            used_at DOUBLE PRECISION
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pwd_reset_tenant "
        "ON password_reset_tokens (tenant_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pwd_reset_user "
        "ON password_reset_tokens (user_id, used_at);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_pwd_reset_expires "
        "ON password_reset_tokens (expires_at);"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_recovery_codes (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE RESTRICT,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            code_hash TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            used_at DOUBLE PRECISION,
            UNIQUE (user_id, code_hash)
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_recovery_codes_tenant "
        "ON user_recovery_codes (tenant_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_recovery_codes_user "
        "ON user_recovery_codes (user_id, used_at);"
    )
    _run_concurrent_index(
        "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS idx_users_tenant_email "
        "ON users (tenant_id, lower(email)) WHERE email IS NOT NULL;",
        "idx_users_tenant_email",
    )
    _run_concurrent_index(
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_login_failures_attempted_at "
        "ON login_failures (attempted_at);",
        "idx_login_failures_attempted_at",
    )


def downgrade() -> None:
    _run_concurrent_index("", "idx_login_failures_attempted_at", drop_first=True)
    _run_concurrent_index("", "idx_users_tenant_email", drop_first=True)
    op.execute("SET LOCAL lock_timeout = '5s';")
    op.execute("SET LOCAL statement_timeout = '15s';")
    op.execute("DROP TABLE IF EXISTS user_recovery_codes;")
    op.execute("DROP TABLE IF EXISTS password_reset_tokens;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS password_changed_at;")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS email;")
