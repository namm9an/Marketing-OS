"""Unit tests for Phase 0 security, container, and test-isolation hygiene."""

import os
import re
from pathlib import Path

from app.core.config import DEFAULT_DB_PATH, settings
from app.memory import store
from app.services.llm_service import redact_credentials

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def test_redact_credentials_covers_modern_key_formats_and_runtime_secrets(monkeypatch):
    aq_key = "AQ." + "Ab8RN6L_testKeyValue1234567890"
    ls_key = "lsv2_pt_" + "abcdef1234567890"
    lf_key = "sk-lf-" + "abcdef1234567890"
    gh_pat = "ghp_" + "1234567890abcdefghij1234567890"
    gh_fine = "github_pat_" + "11ABCDEF0123456789_abcdef0123456789"
    bearer = "Bearer " + "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9"
    runtime_short = "abcdefgh"
    runtime_long = "abcdefgh_longer_suffix_999"

    monkeypatch.setattr(settings, "GEMINI_API_KEY", runtime_short)
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", runtime_long)

    raw = (
        f"aq={aq_key} ls={ls_key} lf={lf_key} gh={gh_pat} fine={gh_fine} "
        f"auth={bearer} ?KEY=upperQuerySecret123 auth_session=sessTok99887766 "
        f"admin_password=unquotedSnakePass99 client_secret=snakeClientSecret99 "
        f'password="my secret passphrase" '
        f"live_short={runtime_short} live_long={runtime_long}"
    )
    redacted = redact_credentials(raw)

    for leaked in (
        aq_key,
        ls_key,
        lf_key,
        gh_pat,
        gh_fine,
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "upperQuerySecret123",
        "sessTok99887766",
        "unquotedSnakePass99",
        "snakeClientSecret99",
        "my secret passphrase",
        runtime_short,
        runtime_long,
        "_longer_suffix_999",
    ):
        assert leaked not in redacted
    assert "REDACTED" in redacted


def test_redact_credentials_preserves_benign_marketing_and_hyphenated_words():
    benign = (
        "Optimize token usage and highlight our secret sauce, API strategy, "
        "risk-management, disk-encryption, task-orchestration, and flask-cors-middleware "
        "against CoreWeave and Nebius."
    )
    assert redact_credentials(benign) == benign


def test_redact_credentials_handles_non_string_inputs():
    assert redact_credentials(None) == ""
    assert redact_credentials("") == ""
    assert redact_credentials(12345) == "12345"
    assert "REDACTED" in redact_credentials(b"password=byteSecretValue99")
    assert "REDACTED" in redact_credentials(ValueError("AQ." + "Ab8RN6L_excSecretValue12345"))


def test_create_thread_redacts_secrets_before_truncation():
    secret = "AQ." + "Ab8RN6L_straddleBoundarySecret987654321"
    raw_title = ("A" * 110) + " " + secret
    tid = store.create_thread("agent:branding", title=raw_title)
    thread = store.get_thread(tid)
    assert thread is not None
    assert "AQ." not in thread["title"]
    assert "Ab8RN6L" not in thread["title"]
    assert "REDACTED" in thread["title"]
    assert len(thread["title"]) <= 120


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
