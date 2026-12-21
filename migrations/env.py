"""Alembic environment resolving DATABASE_URL dynamically from env or app settings."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import settings
from app.db.backend import is_postgres, sqlalchemy_pg_url

config = context.config

if config.config_file_name is not None and not config.attributes.get("skip_logging_config"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = None


def _get_url() -> str:
    raw = (
        config.attributes.get("database_url")
        or os.environ.get("DATABASE_URL")
        or settings.DATABASE_URL
        or config.get_main_option("sqlalchemy.url")
        or ""
    ).strip()
    if is_postgres(raw):
        return sqlalchemy_pg_url(raw)
    if raw:
        return raw
    raise RuntimeError(
        "DATABASE_URL is required for Alembic migrations (e.g. postgresql://user:pass@host:5432/db)."
    )


def run_migrations_offline() -> None:
    """Emit SQL scripts without opening a live database connection."""
    url = _get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        transaction_per_migration=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against the live PostgreSQL connection."""
    url = _get_url()
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = url
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
