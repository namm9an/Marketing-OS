"""End-to-end production-readiness verification gate & local-evidence scorecard.

Runs executable verification dimensions, security & IaC static policy checks,
concurrent load/latency probing, backup/restore checksum integrity drill, and
deterministic offline evals. Never fabricates passing scores or counts skipped
external checks (e.g., live cloud/LLM runs without credentials) as passed.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import contextlib
import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import settings
from app.db import database
from app.db.grounded_seed import seed_grounded_knowledge


CORE_IAC_ENV_VARS = frozenset({
    "ENVIRONMENT",
    "DATABASE_URL",
    "REDIS_URL",
    "LLM_PROVIDER",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "ALLOWED_ORIGINS",
    "SESSION_COOKIE_SECURE",
    "TRUST_FORWARDED_FOR",
})


_LOCAL_ONLY_FILES = frozenset({
    "app/eval/verification_harness.py",
    "app/eval/reality_simulation.py",
    "tools/verify_codebase.py",
    "tools/verify_phase.py",
    "tests/test_preview_routes.py",
    "tests/test_reality_edge_cases.py",
    "tests/test_verification_harness.py",
    "Dockerfile",
})


def compute_candidate_fingerprint(root: Path = ROOT) -> Dict[str, Any]:
    """Compute a deterministic SHA-256 content fingerprint across publishable backend, tests, migrations, and IaC."""
    h_pub = hashlib.sha256()
    h_all = hashlib.sha256()
    patterns = ("app", "tests", "migrations", "scripts", "tools", "infra", ".github")
    explicit = (
        "requirements.txt",
        "requirements-dev.txt",
        "requirements-cloud.txt",
        "alembic.ini",
        "Caddyfile",
        "docker-compose.yml",
        "docker-compose.prod.yml",
        "gunicorn.conf.py",
        "Dockerfile",
        ".dockerignore",
    )
    files: List[Path] = []
    for pat in patterns:
        p = root / pat
        if p.exists():
            for fp in sorted(p.rglob("*")):
                if (
                    fp.is_file()
                    and "__pycache__" not in fp.parts
                    and not fp.name.endswith(".pyc")
                    and not fp.name.endswith(".db")
                ):
                    files.append(fp)
    for ex in explicit:
        fp = root / ex
        if fp.is_file():
            files.append(fp)
    unique = sorted(set(files))
    pub_count = 0
    for fp in unique:
        rel = fp.relative_to(root).as_posix()
        blob = rel.encode("utf-8") + b"\0" + fp.read_bytes().replace(b"\r\n", b"\n") + b"\0"
        h_all.update(blob)
        if rel not in _LOCAL_ONLY_FILES:
            h_pub.update(blob)
            pub_count += 1
    return {
        "sha256": h_pub.hexdigest(),
        "file_count": pub_count,
        "workspace_sha256": h_all.hexdigest(),
        "workspace_file_count": len(unique),
    }


def _strip_hcl_comments(text: str) -> str:
    """Strip single-line (# and //) and block (/* ... */) comments from HCL2 text."""
    no_block = re.sub(r"/\*[\s\S]*?\*/", "", text)
    lines: List[str] = []
    for line in no_block.splitlines():
        cleaned = re.sub(r"(^|\s)(?:#|//).*$", "", line)
        lines.append(cleaned)
    return "\n".join(lines)


@contextlib.contextmanager
def _isolated_sqlite_settings(db_path: Path) -> Iterator[None]:
    """Temporarily bind isolated SQLite offline test settings and restore all originals cleanly."""
    saved = {
        "DB_PATH": settings.DB_PATH,
        "DATABASE_URL": settings.DATABASE_URL,
        "REDIS_URL": settings.REDIS_URL,
        "GEMINI_API_KEY": settings.GEMINI_API_KEY,
        "LLM_PROVIDER": settings.LLM_PROVIDER,
        "VERTEX_PROJECT_ID": settings.VERTEX_PROJECT_ID,
        "AWS_REGION": settings.AWS_REGION,
        "AZURE_FOUNDRY_ENDPOINT": settings.AZURE_FOUNDRY_ENDPOINT,
        "ENVIRONMENT": settings.ENVIRONMENT,
        "ENFORCE_CSRF": settings.ENFORCE_CSRF,
    }
    settings.DB_PATH = db_path
    settings.DATABASE_URL = ""
    settings.REDIS_URL = ""
    settings.GEMINI_API_KEY = ""
    settings.LLM_PROVIDER = "gemini_api"
    settings.VERTEX_PROJECT_ID = ""
    settings.AWS_REGION = ""
    settings.AZURE_FOUNDRY_ENDPOINT = ""
    settings.ENVIRONMENT = "test"
    settings.ENFORCE_CSRF = False
    database.reset_db_state()
    try:
        yield
    finally:
        database.reset_db_state()
        for attr, val in saved.items():
            setattr(settings, attr, val)


def audit_terraform_templates(root: Path = ROOT) -> Dict[str, Any]:
    """Independent HCL2 static policy audit across infra/{aws,azure,gcp}/."""
    findings: List[str] = []
    clouds = ("aws", "azure", "gcp")
    required_files = ("versions.tf", "variables.tf", "main.tf", "outputs.tf")
    env_sets: Dict[str, set] = {}

    forbidden_patterns: List[Tuple[str, str]] = [
        (r"publicly_accessible\s*=\s*true", "publicly accessible database"),
        (r"public_network_access_enabled\s*=\s*true", "public network access enabled on data store"),
        (r"ipv4_enabled\s*=\s*true", "public IPv4 enabled on Cloud SQL"),
        (r"storage_encrypted\s*=\s*false", "unencrypted DB storage"),
        (r"at_rest_encryption_enabled\s*=\s*false", "Redis at-rest encryption disabled"),
        (r"transit_encryption_enabled\s*=\s*false", "Redis transit encryption disabled"),
        (r"non_ssl_port_enabled\s*=\s*true", "Redis non-SSL port enabled"),
        (r"allow_insecure_connections\s*=\s*true", "insecure HTTP ingress enabled"),
        (r"marketing2026", "default admin password literal in IaC"),
        (r"AIza[A-Za-z0-9_-]{15,}", "hardcoded Gemini API key in IaC"),
        (r"(?:AKIA|ASIA)[0-9A-Z]{16}", "hardcoded AWS access key in IaC"),
        (r"roles/owner|roles/editor", "overbroad GCP IAM role"),
        (r'role_definition_name\s*=\s*"(?:Owner|Contributor)"', "overbroad Azure RBAC role"),
        (r'(?:"Action"|actions)\s*[:=]\s*\[\s*"\*"\s*\]', "wildcard IAM action"),
    ]

    required_tls_patterns: Dict[str, List[Tuple[str, str]]] = {
        "aws": [
            (r"rds\.force_ssl", "RDS force_ssl parameter group"),
            (r"transit_encryption_enabled\s*=\s*true", "ElastiCache TLS in transit"),
            (r"from_port\s*=\s*5432[\s\S]{0,200}source_security_group_id", "ECS egress to Postgres 5432"),
            (r"from_port\s*=\s*6379[\s\S]{0,200}source_security_group_id", "ECS egress to Redis 6379"),
        ],
        "azure": [
            (r"require_secure_transport", "Azure Postgres require_secure_transport"),
            (r"minimum_tls_version\s*=\s*\"1\.2\"", "Azure Redis TLS 1.2"),
            (r"Key Vault Secrets User", "Azure Managed Identity Key Vault RBAC"),
        ],
        "gcp": [
            (r"ssl_mode\s*=\s*\"ENCRYPTED_ONLY\"", "Cloud SQL ENCRYPTED_ONLY"),
            (r"transit_encryption_mode\s*=\s*\"SERVER_AUTHENTICATION\"", "Memorystore TLS"),
        ],
    }

    for cloud in clouds:
        cdir = root / "infra" / cloud
        if not cdir.is_dir():
            findings.append(f"missing-cloud-dir: infra/{cloud}")
            continue
        combined = []
        for req in required_files:
            fp = cdir / req
            if not fp.is_file():
                findings.append(f"missing-file: infra/{cloud}/{req}")
            else:
                combined.append(_strip_hcl_comments(fp.read_text(encoding="utf-8")))
        text = "\n".join(combined)
        if 'variable "container_image"' not in text:
            findings.append(f"{cloud}: missing container_image variable")
        if "/readyz" not in text:
            findings.append(f"{cloud}: missing /readyz health check")
        if "/healthz" not in text:
            findings.append(f"{cloud}: missing /healthz liveness probe")
        for pat, desc in forbidden_patterns:
            if re.search(pat, text, flags=re.IGNORECASE):
                findings.append(f"{cloud}: forbidden pattern ({desc})")
        for pat, desc in required_tls_patterns.get(cloud, []):
            if not re.search(pat, text, flags=re.IGNORECASE):
                findings.append(f"{cloud}: missing required hardening ({desc})")
        # Extract env var names declared in main.tf
        found_envs = set(re.findall(r'name\s*=\s*"([A-Z0-9_]+)"', text))
        env_sets[cloud] = found_envs
        missing_core = sorted(CORE_IAC_ENV_VARS - found_envs)
        if missing_core:
            findings.append(f"{cloud}: missing core env vars {missing_core}")
        # Check open IPv4/IPv6 CIDR on DB/Redis ports 5432 or 6379
        if re.search(r"from_port\s*=\s*(?:5432|6379)[\s\S]{0,160}(?:0\.0\.0\.0/0|::/0)", text):
            findings.append(f"{cloud}: open wildcard ingress on DB/Redis port")

    tf_cli_available = shutil.which("terraform") is not None
    return {
        "name": "terraform_iac_policy",
        "status": "pass" if not findings else "fail",
        "critical": True,
        "weight": 10,
        "findings": findings,
        "clouds_checked": list(clouds),
        "validation_mode": "static_hcl2_policy_only",
        "terraform_cli_available": tf_cli_available,
        "terraform_cli_validated": False,
    }


def _db_tables_checksum(db_path: Path, tables: Sequence[str]) -> str:
    """Independent clean-room SHA-256 checksum over canonically sorted core rows."""
    h = hashlib.sha256()
    conn = sqlite3.connect(str(db_path))
    try:
        conn.row_factory = sqlite3.Row
        for tbl in tables:
            cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({tbl})").fetchall()]
            order_col = "id" if "id" in cols else cols[0]
            rows = conn.execute(f"SELECT * FROM {tbl} ORDER BY {order_col} ASC").fetchall()
            h.update(f"TABLE:{tbl}:{len(rows)}\n".encode("utf-8"))
            for row in rows:
                d = {k: row[k] for k in sorted(row.keys())}
                h.update(json.dumps(d, sort_keys=True, default=str).encode("utf-8") + b"\n")
    finally:
        conn.close()
    return h.hexdigest()


def run_backup_restore_drill() -> Dict[str, Any]:
    """Execute a real SQLite online backup -> gzip -> restore drill with integrity & SHA-256 parity."""
    tables = ("tenants", "decisions", "memories", "knowledge_units", "a2a_tasks")
    with tempfile.TemporaryDirectory(prefix="assay-backup-drill-") as tmp:
        tmp_path = Path(tmp)
        src_db = tmp_path / "source.db"
        snap_db = tmp_path / "snapshot.db"
        archive_gz = tmp_path / "backup.db.gz"
        restored_db = tmp_path / "restored.db"

        with _isolated_sqlite_settings(src_db):
            database.init_db(force=True)
            seed_grounded_knowledge()
            database.save_decision(
                decision_id="drill-dec-001",
                goal_statement="Verify backup integrity",
                selected_option="Integrity Option",
                confidence="High",
                escalated=False,
                reasoning_source="drill",
                rationale="Backup drill verification record",
                risks="None",
                tenant_id="default",
            )
            src_hash = _db_tables_checksum(src_db, tables)

            # Online atomic backup via SQLite backup API + gzip compression
            src_conn = sqlite3.connect(str(src_db))
            snap_conn = sqlite3.connect(str(snap_db))
            try:
                src_conn.backup(snap_conn)
            finally:
                snap_conn.close()
                src_conn.close()
            archive_gz.write_bytes(gzip.compress(snap_db.read_bytes()))

            # Restore compressed archive into a brand-new target path and verify integrity + checksum
            restored_db.write_bytes(gzip.decompress(archive_gz.read_bytes()))
            chk_conn = sqlite3.connect(str(restored_db))
            try:
                integrity = chk_conn.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                chk_conn.close()
            dst_hash = _db_tables_checksum(restored_db, tables)
            matched = integrity == "ok" and src_hash == dst_hash and archive_gz.stat().st_size > 1024
            return {
                "name": "backup_restore_drill",
                "status": "pass" if matched else "fail",
                "critical": True,
                "weight": 10,
                "detail": {
                    "integrity_check": integrity,
                    "source_sha256": src_hash,
                    "restored_sha256": dst_hash,
                    "matched": matched,
                    "archive_bytes": archive_gz.stat().st_size,
                    "tables_verified": list(tables),
                },
            }


def run_concurrent_load_probe(concurrency: int = 8, total_requests: int = 24) -> Dict[str, Any]:
    """Run real concurrent requests across /healthz, /api/v1/content/personas, /mcp, and /a2a."""
    from app.core.m2m_auth import create_m2m_api_key
    from app.core.rate_limiter import rate_limiter
    from app.main import app as flask_app

    with tempfile.TemporaryDirectory(prefix="assay-load-probe-") as tmp:
        with _isolated_sqlite_settings(Path(tmp) / "load.db"):
            database.init_db(force=True)
            seed_grounded_knowledge()
            rate_limiter.reset()
            key_rec = create_m2m_api_key(
                "load-probe-client",
                tenant_id="default",
                role="operator",
                scopes=["read", "execute_ai"],
                daily_limit=200,
                burst_limit=200,
            )
            auth_headers = {"Authorization": f"Bearer {key_rec['api_key']}"}
            latencies_ms: List[float] = []
            errors: List[str] = []

            def _hit(idx: int) -> None:
                c = flask_app.test_client()
                t0 = time.perf_counter()
                mode = idx % 4
                try:
                    if mode == 0:
                        r = c.get("/healthz")
                    elif mode == 1:
                        r = c.get("/api/v1/content/personas", headers=auth_headers)
                    elif mode == 2:
                        r = c.post(
                            "/mcp",
                            json={"jsonrpc": "2.0", "id": idx, "method": "tools/list", "params": {}},
                            headers=auth_headers,
                        )
                    else:
                        r = c.post(
                            "/a2a",
                            json={
                                "jsonrpc": "2.0",
                                "id": idx,
                                "method": "tasks/send",
                                "params": {
                                    "id": f"load-task-{idx}",
                                    "message": {"role": "user", "parts": [{"kind": "text", "text": "Plan B200 positioning"}]},
                                    "metadata": {"skill": "branding"},
                                },
                            },
                            headers=auth_headers,
                        )
                    dt = (time.perf_counter() - t0) * 1000.0
                    latencies_ms.append(dt)
                    if r.status_code != 200:
                        errors.append(f"req-{idx} mode={mode} status={r.status_code}")
                        return
                    if mode == 2:
                        body = r.get_json(silent=True) or {}
                        if "error" in body or not (body.get("result") or {}).get("tools"):
                            errors.append(f"req-{idx} mcp_error={body.get('error')}")
                    elif mode == 3:
                        body = r.get_json(silent=True) or {}
                        state = ((body.get("result") or {}).get("status") or {}).get("state")
                        if "error" in body or state != "completed":
                            errors.append(f"req-{idx} a2a_state={state} error={body.get('error')}")
                except Exception as exc:
                    errors.append(f"req-{idx} mode={mode} exc={type(exc).__name__}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as pool:
                list(pool.map(_hit, range(total_requests)))

            latencies_ms.sort()
            p50 = latencies_ms[len(latencies_ms) // 2] if latencies_ms else 0.0
            p95 = latencies_ms[min(len(latencies_ms) - 1, int(len(latencies_ms) * 0.95))] if latencies_ms else 0.0
            ok = len(errors) == 0 and len(latencies_ms) == total_requests and p95 < 5000.0
            return {
                "name": "concurrent_load_probe",
                "status": "pass" if ok else "fail",
                "critical": True,
                "weight": 10,
                "detail": {
                    "concurrency": concurrency,
                    "total_requests": total_requests,
                    "errors": len(errors),
                    "p50_ms": round(p50, 2),
                    "p95_ms": round(p95, 2),
                    "sample_errors": errors[:5],
                },
            }


_ALLOWED_SKIP_STATUSES = frozenset({"skipped_no_credentials", "skipped_not_requested"})


def evaluate_readiness_verdict(checks: Sequence[Dict[str, Any]], *, target_score: float = 90.0) -> Dict[str, Any]:
    """Compute honest weighted readiness score & verdict; skipped checks NEVER receive passed credit."""
    passed_count = 0
    failed_count = 0
    skipped_count = 0
    critical_failures: List[str] = []
    critical_skips: List[str] = []
    earned_weight = 0.0
    total_weight = 0.0
    applicable_weight = 0.0

    for chk in checks:
        raw_st = str(chk.get("status") or "").strip().lower()
        name = str(chk.get("name") or "unnamed")
        w = float(chk.get("weight", 0.0))
        crit = bool(chk.get("critical", False))
        total_weight += w
        if raw_st == "pass":
            passed_count += 1
            earned_weight += w
            applicable_weight += w
        elif raw_st in _ALLOWED_SKIP_STATUSES:
            # Skipped checks NEVER receive passed credit; critical skips MUST block readiness.
            skipped_count += 1
            if crit:
                critical_skips.append(name)
        else:
            # Explicit 'fail' OR any unrecognized/unknown status fails closed.
            failed_count += 1
            applicable_weight += w
            if crit:
                critical_failures.append(name)

    overall_score = round((earned_weight / total_weight) * 100.0, 1) if total_weight > 0 else 0.0
    local_applicable_score = round((earned_weight / applicable_weight) * 100.0, 1) if applicable_weight > 0 else 0.0

    if critical_failures or critical_skips or failed_count > 0:
        verdict = "BLOCKED"
    elif overall_score >= target_score:
        verdict = "READY"
    elif local_applicable_score >= target_score and skipped_count > 0:
        verdict = "READY_LOCAL_CAVEATS"
    else:
        verdict = "BLOCKED"

    return {
        "verdict": verdict,
        "score": overall_score,
        "local_applicable_score": local_applicable_score,
        "target_score": target_score,
        "passed": passed_count,
        "failed": failed_count,
        "skipped": skipped_count,
        "total_checks": len(checks),
        "critical_failures": critical_failures,
        "critical_skips": critical_skips,
    }


def _run_subprocess(
    cmd: Sequence[str],
    *,
    cwd: Path,
    env: Optional[Dict[str, str]] = None,
    timeout: int = 300,
) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            list(cmd),
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc.stdout or ""), f"Command timed out after {timeout}s: {exc.stderr or ''}"


def _run_standalone_architecture_audit(root: Path) -> Dict[str, Any]:
    """Clean-tree architectural layer & AST audit used when local-only harness is not present."""
    findings: List[str] = []
    files_checked = 0
    allowed_main_callers = frozenset({
        "app/main.py",
        "app/recordings/capture.py",
        "app/eval/verification_harness.py",
        "app/eval/reality_simulation.py",
    })
    for folder in ("app", "tools"):
        base = root / folder
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if "__pycache__" in py_file.parts:
                continue
            rel = py_file.relative_to(root).as_posix()
            files_checked += 1
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
            except SyntaxError as exc:
                findings.append(f"syntax-error: {rel}: {exc}")
                continue
            if rel.startswith("app/") and rel not in allowed_main_callers:
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            if alias.name == "app.main" or alias.name.startswith("app.main."):
                                findings.append(f"layer-violation: {rel} imports {alias.name}")
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        if node.module == "app.main" or node.module.startswith("app.main."):
                            findings.append(f"layer-violation: {rel} imports {node.module}")
            if rel.startswith("app/services/"):
                for node in ast.walk(tree):
                    mod = None
                    if isinstance(node, ast.Import):
                        mods = [a.name for a in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        mods = [node.module]
                    else:
                        mods = []
                    for mod in mods:
                        if mod.startswith(("app.graph", "app.agents", "app.main")):
                            findings.append(f"service-layer-violation: {rel} imports {mod}")
    return {
        "all_passed": len(findings) == 0,
        "mode": "standalone_clean_tree",
        "files_checked": files_checked,
        "findings": findings,
    }


def run_production_readiness_gate(
    *,
    run_pytest: bool = True,
    run_live_evals: bool = False,
    write_reports: bool = True,
) -> Dict[str, Any]:
    """Execute the full production-readiness gate and return structured audit data."""
    fp = compute_candidate_fingerprint(ROOT)
    checks: List[Dict[str, Any]] = []

    # 1. Verification Harness + Reality Simulation (or standalone clean-tree architecture audit in CI) (weight 25)
    try:
        from app.eval.verification_harness import run_full_verification

        has_harness = True
    except ImportError:
        run_full_verification = None  # type: ignore[assignment]
        has_harness = False

    if has_harness and run_full_verification is not None:
        with tempfile.TemporaryDirectory(prefix="assay-harness-gate-") as tmp_h:
            with _isolated_sqlite_settings(Path(tmp_h) / "harness.db"):
                harness = run_full_verification(include_reality=True)
        checks.append({
            "name": "verification_harness_and_reality_sim",
            "status": "pass" if harness["all_passed"] else "fail",
            "critical": True,
            "weight": 25,
            "detail": {
                "mode": "full_harness",
                "dimensions_passed": harness["passed_count"],
                "total_dimensions": harness["total_dimensions"],
                "reality_passed": harness["reality_simulation"]["passed"],
                "reality_total": harness["reality_simulation"]["total"],
            },
        })
    else:
        arch = _run_standalone_architecture_audit(ROOT)
        checks.append({
            "name": "verification_harness_and_reality_sim",
            "status": "pass" if arch["all_passed"] else "fail",
            "critical": True,
            "weight": 25,
            "detail": arch,
        })

    # 2. Full backend pytest suite (weight 25)
    if run_pytest:
        pytest_env = {
            **dict(os.environ),
            "LLM_PROVIDER": "gemini_api",
            "VERTEX_PROJECT_ID": "",
            "AWS_REGION": "",
            "AZURE_FOUNDRY_ENDPOINT": "",
        }
        rc, out, err = _run_subprocess(
            [sys.executable, "-m", "pytest", "-q", "tests", "--tb=short"],
            cwd=ROOT,
            env=pytest_env,
            timeout=600,
        )
        checks.append({
            "name": "pytest_full_suite",
            "status": "pass" if rc == 0 else "fail",
            "critical": True,
            "weight": 25,
            "detail": {
                "returncode": rc,
                "summary_tail": (out.strip().splitlines()[-3:] if out else []),
                "stderr_tail": (err.strip().splitlines()[-3:] if rc != 0 and err else []),
            },
        })
    else:
        checks.append({
            "name": "pytest_full_suite",
            "status": "SKIPPED_NOT_REQUESTED",
            "critical": True,
            "weight": 25,
            "detail": {"reason": "skipped via --no-pytest"},
        })

    # 3. Offline retrieval + agent evals (weight 15)
    with tempfile.TemporaryDirectory(prefix="assay-eval-gate-") as tmp:
        eval_env = {
            **dict(os.environ),
            "DB_PATH": str(Path(tmp) / "eval.db"),
            "DATABASE_URL": "",
            "REDIS_URL": "",
            "GEMINI_API_KEY": "",
            "LLM_PROVIDER": "gemini_api",
            "VERTEX_PROJECT_ID": "",
            "AWS_REGION": "",
            "AZURE_FOUNDRY_ENDPOINT": "",
            "ENVIRONMENT": "test",
        }
        rc_boot, _out_boot, err_boot = _run_subprocess(
            [sys.executable, "-m", "app.db.bootstrap"], cwd=ROOT, env=eval_env, timeout=120
        )
        rc_ret, out_ret, err_ret = _run_subprocess(
            [sys.executable, "-m", "app.eval.retrieval", "--expand-taxonomy", "--json"],
            cwd=ROOT,
            env=eval_env,
            timeout=120,
        )
        rc_ag, _out_ag, err_ag = _run_subprocess(
            [sys.executable, "-m", "app.eval.agent_eval", "--offline", "--trials", "1"],
            cwd=ROOT,
            env=eval_env,
            timeout=180,
        )
        ret_ok = False
        ret_summary: Dict[str, Any] = {}
        if rc_boot == 0 and rc_ret == 0:
            try:
                payload = json.loads(out_ret)
                d = payload["retrieval"]
                h = payload["hygiene"]
                ood_rec = (d.get("ood_paraphrase") or {}).get("recall@5")
                ret_summary = {
                    "overall": d["overall"],
                    "paraphrase": d["paraphrase"],
                    "ood": d.get("ood_paraphrase"),
                    "junk_ratio": h["junk_ratio"],
                }
                ret_ok = (
                    not d.get("broken_fixtures")
                    and d["overall"]["recall@5"] >= 0.88
                    and d["paraphrase"]["recall@5"] >= 0.85
                    and (ood_rec is not None and ood_rec >= 0.80)
                    and h["junk_ratio"] == 0.0
                )
            except Exception as err:
                ret_summary = {"parse_error": str(err)}
        checks.append({
            "name": "offline_retrieval_and_agent_evals",
            "status": "pass" if (ret_ok and rc_ag == 0) else "fail",
            "critical": True,
            "weight": 15,
            "detail": {
                "retrieval": ret_summary,
                "agent_eval_exit": rc_ag,
                "stderr_tail": (
                    (err_boot or err_ret or err_ag).strip().splitlines()[-3:]
                    if (rc_boot != 0 or rc_ret != 0 or rc_ag != 0)
                    else []
                ),
            },
        })

    # 4. Terraform IaC static security & contract audit (weight 10)
    checks.append(audit_terraform_templates(ROOT))

    # 5. Concurrent load & latency probe (weight 10)
    checks.append(run_concurrent_load_probe())

    # 6. Backup & restore SHA-256 integrity drill (weight 10)
    checks.append(run_backup_restore_drill())

    # 7. Live 32-scenario Social & Content evals (weight 5 — optional without credentials, never fabricated)
    if run_live_evals:
        if not settings.is_live_llm_configured():
            checks.append({
                "name": "live_social_32_scenario_evals",
                "status": "fail",
                "critical": False,
                "weight": 5,
                "detail": {"reason": "--live requested but no live LLM credentials are configured."},
            })
        else:
            rc_live, _out_live, err_live = _run_subprocess(
                [sys.executable, "-m", "app.eval.social_eval", "--live", "--trials", "1"],
                cwd=ROOT,
                timeout=300,
            )
            checks.append({
                "name": "live_social_32_scenario_evals",
                "status": "pass" if rc_live == 0 else "fail",
                "critical": False,
                "weight": 5,
                "detail": {
                    "returncode": rc_live,
                    "stderr_tail": (err_live.strip().splitlines()[-3:] if rc_live != 0 and err_live else []),
                },
            })
    else:
        checks.append({
            "name": "live_social_32_scenario_evals",
            "status": "SKIPPED_NO_CREDENTIALS",
            "critical": False,
            "weight": 5,
            "detail": {"reason": "Live external LLM credentials/authorization not enabled in local offline run."},
        })

    summary = evaluate_readiness_verdict(checks, target_score=90.0)
    report = {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "candidate_fingerprint": fp,
        "summary": summary,
        "checks": checks,
    }

    if write_reports:
        reports_dir = ROOT / "test-reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / "production-readiness-audit.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        md_lines = [
            "# Production Readiness Audit Report",
            "",
            f"- **Generated:** `{report['generated_at']}`",
            f"- **Candidate Fingerprint:** `{fp['sha256']}` ({fp['file_count']} files)",
            f"- **Overall Score:** `{summary['score']} / 100` (local applicable: `{summary['local_applicable_score']} / 100`)",
            f"- **Verdict:** `{summary['verdict']}`",
            f"- **Counts:** `{summary['passed']}` passed · `{summary['failed']}` failed · `{summary['skipped']}` skipped",
            "",
            "| Check | Status | Weight | Critical |",
            "|---|---|---|---|",
        ]
        for c in checks:
            md_lines.append(f"| `{c['name']}` | `{c['status']}` | {c['weight']} | {c['critical']} |")
        (reports_dir / "production-readiness-audit.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-pytest", action="store_true", help="Skip spawning full pytest inside gate.")
    parser.add_argument("--live", action="store_true", help="Include live 32-scenario evals when credentials exist.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report to stdout.")
    args = parser.parse_args()

    report = run_production_readiness_gate(
        run_pytest=not args.no_pytest,
        run_live_evals=args.live,
        write_reports=True,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        s = report["summary"]
        print(
            f"PRODUCTION READINESS GATE: {s['verdict']} | score={s['score']}/100 "
            f"(local={s['local_applicable_score']}/100) | pass={s['passed']} fail={s['failed']} skip={s['skipped']}"
        )
    return 0 if report["summary"]["verdict"] in ("READY", "READY_LOCAL_CAVEATS") else 1


if __name__ == "__main__":
    raise SystemExit(main())
