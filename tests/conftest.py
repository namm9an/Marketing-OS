"""
Pytest Fixtures and Hermetic Environment Isolation
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

_COLLECTION_TMP_DIR = None
_PRIOR_ENV = {}
_ISOLATED_ENV_KEYS = (
    "DB_PATH",
    "DATABASE_URL",
    "REDIS_URL",
    "LANGSMITH_TRACING",
    "LANGSMITH_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


def pytest_configure(config):
    """Redirect DB_PATH and strip telemetry env vars before test collection imports app.*."""
    global _COLLECTION_TMP_DIR, _PRIOR_ENV
    if _COLLECTION_TMP_DIR is not None:
        return
    _PRIOR_ENV = {k: os.environ.get(k) for k in _ISOLATED_ENV_KEYS}
    _COLLECTION_TMP_DIR = tempfile.mkdtemp(prefix="marketing_os_pytest_")
    collection_db = Path(_COLLECTION_TMP_DIR) / "collection.db"
    os.environ["DB_PATH"] = str(collection_db)
    for key in _ISOLATED_ENV_KEYS[1:]:
        os.environ.pop(key, None)
    cfg_mod = sys.modules.get("app.core.config")
    if cfg_mod is not None and hasattr(cfg_mod, "settings"):
        cfg_mod.settings.DB_PATH = collection_db
        cfg_mod.settings.DATABASE_URL = ""
        cfg_mod.settings.REDIS_URL = ""


def pytest_unconfigure(config):
    """Restore env vars and remove the collection temp directory."""
    global _COLLECTION_TMP_DIR, _PRIOR_ENV
    for key, prior in _PRIOR_ENV.items():
        if prior is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = prior
    _PRIOR_ENV = {}
    if _COLLECTION_TMP_DIR:
        shutil.rmtree(_COLLECTION_TMP_DIR, ignore_errors=True)
        _COLLECTION_TMP_DIR = None


@pytest.fixture(scope="session")
def _seeded_db_template(tmp_path_factory):
    """Build one clean seeded SQLite template DB per pytest session (single-file DELETE mode)."""
    from app.core.config import settings
    from app.db.database import get_connection, init_db, reset_db_state
    from app.db.grounded_seed import seed_grounded_knowledge

    template_path = tmp_path_factory.mktemp("db_template") / "seeded.db"
    prior = settings.DB_PATH
    settings.DB_PATH = template_path
    reset_db_state()
    try:
        init_db(force=True)
        seed_grounded_knowledge(only_if_empty=True)
        conn = get_connection()
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            conn.execute("PRAGMA journal_mode = DELETE;")
        finally:
            conn.close()
    finally:
        settings.DB_PATH = prior
        reset_db_state()
    return template_path


@pytest.fixture(autouse=True)
def isolate_test_environment(monkeypatch, tmp_path, _seeded_db_template):
    """
    Ensure hermetic test runs:
    1. Give every test its own copy of the clean seeded SQLite DB (never touching app/data/marketing_os.db).
    2. Keep database._INITIALIZED reset so tests that reassign settings.DB_PATH initialize cleanly.
    3. Isolate model, API key, and observability settings from untracked local .env overrides.
    """
    from app.core.config import settings
    from app.core.rate_limiter import rate_limiter
    from app.db.database import reset_db_state

    test_db = tmp_path / "test.db"
    shutil.copy2(_seeded_db_template, test_db)
    monkeypatch.setattr(settings, "DB_PATH", test_db)
    monkeypatch.setattr(settings, "DATABASE_URL", "")
    monkeypatch.setattr(settings, "REDIS_URL", "")
    monkeypatch.setattr(settings, "DEFAULT_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(settings, "FALLBACK_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "gemini_api")
    monkeypatch.setattr(settings, "VERTEX_PROJECT_ID", "")
    monkeypatch.setattr(settings, "AWS_REGION", "")
    monkeypatch.setattr(settings, "AZURE_FOUNDRY_ENDPOINT", "")
    monkeypatch.setattr(settings, "PUBLIC_BASE_URL", "")
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "")
    rate_limiter._visitor_daily_limit = None
    rate_limiter._ip_daily_limit = None
    rate_limiter._host_daily_limit = None
    reset_db_state()
    try:
        yield
    finally:
        rate_limiter._visitor_daily_limit = None
        rate_limiter._ip_daily_limit = None
        rate_limiter._host_daily_limit = None
        reset_db_state()
