"""Container, CI/CD workflow, DB bootstrap, import isolation, and health/readiness probe tests."""

import os
import re
import subprocess
import sys
from pathlib import Path
import yaml
from app.core.config import settings
from app.db.bootstrap import bootstrap
from app.db.database import get_connection, reset_db_state
from app.core.config import DEFAULT_DB_PATH, settings
from app.memory import store
from app.services.llm_service import redact_credentials
import hashlib
import sqlite3
from unittest.mock import patch
import pytest
from app.core.rate_limiter import RateLimiter
from app.core.security import LoginRateLimiter, SessionStore, login_rate_limiter, session_store
from app.main import app


ROOT_DIR = Path(__file__).resolve().parent.parent


def test_importing_config_and_main_has_zero_filesystem_or_db_side_effects(tmp_path):
    """Importing app.core.config and app.main must not create DB_PATH or its parent dir."""
    untouched_dir = tmp_path / "never_created_dir"
    untouched_db = untouched_dir / "app.db"
    env = {
        **os.environ,
        "DB_PATH": str(untouched_db),
        "GEMINI_API_KEY": "",
        "ENVIRONMENT": "test",
    }
    proc = subprocess.run(
        [sys.executable, "-c", "import app.core.config, app.main"],
        cwd=str(ROOT_DIR),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert not untouched_dir.exists()
    assert not untouched_db.exists()


def test_bootstrap_creates_db_seeds_corpus_and_is_idempotent(tmp_path, monkeypatch):
    boot_db = tmp_path / "nested" / "boot.db"
    monkeypatch.setattr(settings, "DB_PATH", boot_db)
    reset_db_state()

    bootstrap()
    assert boot_db.exists()
    conn = get_connection()
    try:
        ku_count_1 = conn.execute("SELECT COUNT(*) FROM knowledge_units").fetchone()[0]
        edge_count_1 = conn.execute("SELECT COUNT(*) FROM edges WHERE namespace = 'corpus:global'").fetchone()[0]
    finally:
        conn.close()

    assert ku_count_1 >= 20
    assert edge_count_1 > 0

    # Second run must be idempotent
    bootstrap()
    conn = get_connection()
    try:
        ku_count_2 = conn.execute("SELECT COUNT(*) FROM knowledge_units").fetchone()[0]
        edge_count_2 = conn.execute("SELECT COUNT(*) FROM edges WHERE namespace = 'corpus:global'").fetchone()[0]
    finally:
        conn.close()

    assert ku_count_2 == ku_count_1
    assert edge_count_2 == edge_count_1


def test_dockerfile_and_requirements_hygiene():
    dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
    if (ROOT_DIR / "frontend").is_dir():
        assert "FROM --platform=$BUILDPLATFORM node:22-slim" in dockerfile
        assert "RUN npm ci" in dockerfile
    assert "RUN npm install" not in dockerfile
    assert re.search(r"^\s*USER\s+appuser\b", dockerfile, re.MULTILINE)
    assert "/usr/sbin/nologin" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "python -m app.db.bootstrap" in dockerfile
    assert "exec gunicorn" in dockerfile
    assert "--access-logfile -" in dockerfile
    assert "--error-logfile -" in dockerfile

    reqs = (ROOT_DIR / "requirements.txt").read_text(encoding="utf-8")
    assert "tzdata==" in reqs
    for unused in ("requests==", "playwright==", "beautifulsoup4==", "langchain=="):
        assert unused not in reqs

    dev_reqs = (ROOT_DIR / "requirements-dev.txt").read_text(encoding="utf-8")
    for tool in ("-r requirements.txt", "pytest==", "ruff==", "pip-audit=="):
        assert tool in dev_reqs


def test_compose_render_and_workflows_yaml_contracts():
    compose = yaml.safe_load((ROOT_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    svc = compose["services"]["marketing-os"]
    assert any(str(p).endswith(":10000") and "127.0.0.1" in str(p) for p in svc["ports"])
    assert "no-new-privileges:true" in svc["security_opt"]
    assert svc["read_only"] is True
    assert "ALL" in svc["cap_drop"]
    assert "marketing-os-data:/app/data" in svc["volumes"]
    env_text = "\n".join(svc["environment"])
    assert "marketing2026" not in env_text
    assert "DB_PATH=/app/data/marketing_os.db" in env_text

    render_files = [n for n in ("render.yaml", "render-preview.yaml") if (ROOT_DIR / n).is_file()]
    assert "render.yaml" in render_files
    for name in render_files:
        body = (ROOT_DIR / name).read_text(encoding="utf-8")
        parsed = yaml.safe_load(body)
        assert parsed["services"][0]["branch"] == "main"
        assert "SESSION_SECRET_KEY" not in body

    ci = yaml.safe_load((ROOT_DIR / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert {"backend", "frontend", "container-security"}.issubset(ci["jobs"].keys())
    backend_steps = "\n".join(step.get("run", "") for step in ci["jobs"]["backend"]["steps"])
    assert "payload['retrieval']" in backend_steps
    assert "pip-audit" in backend_steps
    frontend_steps = ci["jobs"]["frontend"]["steps"]
    pw_step = next(s for s in frontend_steps if "playwright.built.config.js" in s.get("run", ""))
    assert pw_step.get("working-directory") == "frontend"

    deploy = yaml.safe_load((ROOT_DIR / ".github" / "workflows" / "deploy.yml").read_text(encoding="utf-8"))
    assert {"build-and-push", "deploy"}.issubset(deploy["jobs"].keys())
    build_if = deploy["jobs"]["build-and-push"]["if"]
    assert "workflow_run.event == 'push'" in build_if
    assert "head_repository.full_name == github.repository" in build_if
    deploy_job = deploy["jobs"]["deploy"]
    assert deploy_job["environment"] == "production"
    ssh_step = deploy_job["steps"][0]
    assert "VPS_SSH_FINGERPRINT" in ssh_step["with"]["fingerprint"]
    assert "PREV_IMAGE" in ssh_step["with"]["script"]


def test_dockerignore_and_dockerfile_hygiene():
    active_rules = {
        line.strip()
        for line in (ROOT_DIR / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in ("*.db", "**/*.db", ".env", "**/.env", "tests/", "frontend/tests/"):
        assert required in active_rules
    dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert not re.search(r"^\s*COPY\s+\S*tests\b", dockerfile, re.MULTILINE)


def test_pytest_collection_and_runtime_db_paths_are_isolated():
    assert settings.DB_PATH.resolve() != DEFAULT_DB_PATH.resolve()
    env_db = os.environ.get("DB_PATH")
    assert env_db is not None
    assert Path(env_db).resolve() != DEFAULT_DB_PATH.resolve()


def test_healthz_is_always_200_without_database(tmp_path, monkeypatch):
    missing_db = tmp_path / "does_not_exist.db"
    monkeypatch.setattr(settings, "DB_PATH", missing_db)
    client = app.test_client()
    res = client.get("/healthz")
    assert res.status_code == 200
    assert res.get_json()["status"] == "alive"
    assert res.headers.get("Cache-Control") == "no-store"
    assert not missing_db.exists()


def test_readyz_and_api_health_return_503_when_db_missing_or_broken(tmp_path, monkeypatch):
    client = app.test_client()

    # Healthy baseline
    r_ready_ok = client.get("/readyz")
    r_api_ok = client.get("/api/health")
    assert r_ready_ok.status_code == 200
    assert r_api_ok.status_code == 200
    assert r_ready_ok.headers.get("Cache-Control") == "no-store"
    assert "no-store" in r_api_ok.headers.get("Cache-Control", "")

    # Missing DB file -> 503 without auto-creating a blank file (even if forged cookie hits /api/me)
    missing_db = tmp_path / "missing.db"
    monkeypatch.setattr(settings, "DB_PATH", missing_db)
    client.set_cookie("auth_session", "forged-pre-bootstrap-token")
    assert client.get("/api/me").status_code == 503
    assert not missing_db.exists()

    r_ready = client.get("/readyz")
    r_api = client.get("/api/health")
    assert r_ready.status_code == 503
    assert r_ready.get_json()["database"] == "unavailable"
    assert r_api.status_code == 503
    assert r_api.get_json()["status"] == "degraded"
    assert r_api.get_json()["database"] == "unavailable"
    assert not missing_db.exists()

    # Empty uninitialized SQLite file (missing core tables) -> 503 and stays 0 bytes (read-only probe)
    empty_db = tmp_path / "empty.db"
    empty_db.write_bytes(b"")
    monkeypatch.setattr(settings, "DB_PATH", empty_db)
    assert client.get("/readyz").status_code == 503
    assert client.get("/api/health").status_code == 503
    assert empty_db.stat().st_size == 0

    # Exception in sqlite3.connect -> 503 with zero raw exception string leaked
    with patch("app.main.sqlite3.connect", side_effect=sqlite3.OperationalError("secret_internal_db_path_leak")):
        r_err = client.get("/api/health")
        assert r_err.status_code == 503
        assert "secret_internal_db_path_leak" not in r_err.get_data(as_text=True)


def test_observability_caddy_compose_and_alert_script_contracts():
    """Verify active Caddy rule blocks /metrics, compose passes observability vars, and alert_check.py compiles."""
    import py_compile

    caddy_lines = [
        ln.strip()
        for ln in (ROOT_DIR / "Caddyfile").read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    caddy_active = "\n".join(caddy_lines)
    assert "path /metrics" in caddy_active
    assert "respond @metrics 403" in caddy_active

    prod = yaml.safe_load((ROOT_DIR / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    for svc_name in ("api", "worker"):
        env_text = "\n".join(prod["services"][svc_name]["environment"])
        for var in (
            "LOG_LEVEL=",
            "OTEL_ENABLED=",
            "OTEL_EXPORTER_OTLP_ENDPOINT=",
            "LANGFUSE_PUBLIC_KEY=",
            "LANGFUSE_SECRET_KEY=",
            "LANGSMITH_TRACING=",
            "LANGSMITH_API_KEY=",
            "METRICS_AUTH_TOKEN=",
        ):
            assert var in env_text, f"Missing {var} in docker-compose.prod.yml {svc_name}"

    alert_script = ROOT_DIR / "scripts" / "alert_check.py"
    assert alert_script.is_file()
    py_compile.compile(str(alert_script), doraise=True)


def test_production_vps_stack_alembic_backups_and_ci_matrix_contracts():
    assert (ROOT_DIR / "alembic.ini").is_file()
    assert (ROOT_DIR / "migrations" / "env.py").is_file()
    assert (ROOT_DIR / "migrations" / "versions" / "001_initial_schema.py").is_file()
    assert (ROOT_DIR / "Caddyfile").is_file()
    assert (ROOT_DIR / "scripts" / "backup_pg.sh").is_file()
    assert (ROOT_DIR / "scripts" / "restore_pg.sh").is_file()
    assert (ROOT_DIR / "docs" / "runbook.md").is_file()

    prod = yaml.safe_load((ROOT_DIR / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    svcs = prod["services"]
    assert {"caddy", "postgres", "redis", "api", "worker"}.issubset(svcs.keys())
    assert "pgvector/pgvector:pg16" in svcs["postgres"]["image"]
    assert "redis:7-alpine" in svcs["redis"]["image"]
    assert "noeviction" in svcs["redis"]["command"]
    assert "shared_buffers=2GB" in svcs["postgres"]["command"]
    assert any("LANGGRAPH_STRICT_MSGPACK=true" in e for e in svcs["api"]["environment"])
    assert svcs["api"]["read_only"] is True
    assert svcs["worker"]["read_only"] is True
    # API and worker must have outbound network (edge) for Gemini; DB and Redis stay internal-only
    assert "edge" in svcs["api"]["networks"] and "internal" in svcs["api"]["networks"]
    assert "edge" in svcs["worker"]["networks"] and "internal" in svcs["worker"]["networks"]
    assert svcs["postgres"]["networks"] == ["internal"]
    assert svcs["redis"]["networks"] == ["internal"]

    restore_sh = (ROOT_DIR / "scripts" / "restore_pg.sh").read_text(encoding="utf-8")
    assert "DOCKER_COMPOSE_FILE" in restore_sh
    backup_sh_check = (ROOT_DIR / "scripts" / "backup_pg.sh").read_text(encoding="utf-8")
    assert "TMP_FILE=" in backup_sh_check and "mv \"${TMP_FILE}\"" in backup_sh_check

    ci = yaml.safe_load((ROOT_DIR / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    assert "backend-postgres-redis" in ci["jobs"]
    pg_job = ci["jobs"]["backend-postgres-redis"]
    assert "pgvector/pgvector:pg16" in pg_job["services"]["postgres"]["image"]
    assert "redis:7-alpine" in pg_job["services"]["redis"]["image"]

    caddy = (ROOT_DIR / "Caddyfile").read_text(encoding="utf-8")
    assert "Strict-Transport-Security" in caddy
    assert "flush_interval -1" in caddy

    backup_sh = (ROOT_DIR / "scripts" / "backup_pg.sh").read_text(encoding="utf-8")
    assert "pg_dump" in backup_sh and "pg_restore --list" in backup_sh and "compat.objectstorage" in backup_sh

    dockerfile = (ROOT_DIR / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY alembic.ini ./" in dockerfile
    assert "COPY migrations/ migrations/" in dockerfile
