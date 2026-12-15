"""Unit tests for Phase 1 CI/CD, container hardening, and import-time bootstrap isolation."""

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

from app.core.config import settings
from app.db.bootstrap import bootstrap
from app.db.database import get_connection, reset_db_state

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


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
