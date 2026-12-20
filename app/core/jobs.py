"""
SQLite-Backed Async Job Manager with Bounded ThreadPoolExecutor & SSE Event Streaming.
"""

import atexit
import json
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Optional

from app.core.auth import reset_tenant_context, set_tenant_context
from app.core.config import settings
from app.core.deadlines import request_deadline
from app.core.exceptions import AppException, PersistenceError
from app.core.primitives import new_id, now_iso
from app.core.rate_limiter import rate_limiter
from app.db.database import init_db, retry_on_locked, safe_rollback as _safe_rollback
from app.services.llm_service import quota_reservation_scope, redact_credentials

log = logging.getLogger(__name__)


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact_credentials(value)
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_obj(v) for v in value]
    return value


def _connect_path(db_path: Path, timeout: float = 10.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute(f"PRAGMA busy_timeout = {max(1, int(timeout * 1000))};")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn
    except Exception:
        conn.close()
        raise


def _safe_json_loads(raw: Optional[str]) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _decode_job(row: sqlite3.Row) -> Dict[str, Any]:
    job = dict(row)
    res_raw = job.pop("result_json", None)
    err_raw = job.pop("error_json", None)
    job["result"] = _safe_json_loads(res_raw)
    job["error"] = _safe_json_loads(err_raw)
    return job


class JobManager:
    """Manages async 202 Accepted workflow jobs persisted in SQLite for multi-worker polling & SSE."""

    def __init__(self, max_workers: int = 4):
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="assay-job")

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)

    @retry_on_locked()
    def _create_job_db(
        self,
        db_path: Path,
        job_id: str,
        tenant_id: str,
        user_id: Optional[str],
        username: Optional[str],
        job_type: str,
        now_ts: float,
    ) -> Dict[str, Any]:
        init_db()
        conn = _connect_path(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO jobs (id, tenant_id, user_id, username, job_type, status, progress_stage, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'queued', 'queued', ?)",
                (job_id, tenant_id, user_id, username, job_type, now_ts),
            )
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            conn.execute("COMMIT")
            return _decode_job(row)
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def create_job(
        self,
        *,
        tenant_id: str,
        user_id: Optional[str],
        username: Optional[str],
        job_type: str,
    ) -> Dict[str, Any]:
        job_id = new_id()
        try:
            return self._create_job_db(settings.DB_PATH, job_id, tenant_id, user_id, username, job_type, time.time())
        except sqlite3.Error as exc:
            log.exception("Failed to create async job record")
            raise PersistenceError("Job store unavailable") from exc

    @retry_on_locked()
    def _update_job_db(
        self,
        db_path: Path,
        job_id: str,
        tenant_id: str,
        *,
        status: str,
        progress_stage: str,
        started_at: Optional[str] = None,
        finished_at: Optional[str] = None,
        result_json: Optional[str] = None,
        error_json: Optional[str] = None,
    ) -> None:
        if not db_path.is_file():
            return
        conn = _connect_path(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE jobs SET status = ?, progress_stage = ?, "
                "started_at = COALESCE(?, started_at), finished_at = COALESCE(?, finished_at), "
                "result_json = COALESCE(?, result_json), error_json = COALESCE(?, error_json), "
                "updated_at = ? WHERE id = ? AND tenant_id = ?",
                (status, progress_stage, started_at, finished_at, result_json, error_json, time.time(), job_id, tenant_id),
            )
            conn.execute("COMMIT")
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    @retry_on_locked()
    def _get_job_db(self, target: Path, job_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
        db_uri = f"{target.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True, timeout=5.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000;")
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND tenant_id = ?",
                (job_id, tenant_id),
            ).fetchone()
            return _decode_job(row) if row is not None else None
        finally:
            conn.close()

    def get_job(self, job_id: str, *, tenant_id: str, db_path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
        target = db_path or settings.DB_PATH
        if not target.is_file():
            return None
        try:
            return self._get_job_db(target, job_id, tenant_id)
        except sqlite3.Error as exc:
            log.exception("Failed to read async job record")
            raise PersistenceError("Job store unavailable") from exc

    def submit(
        self,
        job_id: str,
        *,
        tenant_id: str,
        tenant_name: str,
        tenant_industry: str,
        user_id: Optional[str],
        username: Optional[str],
        role: Optional[str],
        fn: Callable[[], Dict[str, Any]],
        reservation_id: Optional[str] = None,
        deadline_seconds: Optional[float] = None,
    ):
        """Dispatch work to the bounded executor with full tenant, quota, and deadline context."""
        captured_db_path = settings.DB_PATH
        eff_deadline = deadline_seconds if deadline_seconds is not None else settings.ASYNC_JOB_DEADLINE_SECONDS

        def _worker():
            tok = set_tenant_context(
                tenant_id=tenant_id,
                tenant_name=tenant_name,
                tenant_industry=tenant_industry,
                user_id=user_id,
                username=username,
                role=role,
            )
            try:
                self._update_job_db(
                    captured_db_path,
                    job_id,
                    tenant_id,
                    status="running",
                    progress_stage="running",
                    started_at=now_iso(),
                )
                with request_deadline(eff_deadline), quota_reservation_scope(reservation_id):
                    result = fn()
                self._update_job_db(
                    captured_db_path,
                    job_id,
                    tenant_id,
                    status="succeeded",
                    progress_stage="completed",
                    finished_at=now_iso(),
                    result_json=json.dumps(_redact_obj(result), ensure_ascii=False),
                )
            except AppException as exc:
                err_payload = {
                    "error": exc.error_code,
                    "message": redact_credentials(str(exc)),
                    "status": exc.status_code,
                }
                if exc.retry_after is not None:
                    err_payload["retry_after"] = exc.retry_after
                try:
                    self._update_job_db(
                        captured_db_path,
                        job_id,
                        tenant_id,
                        status="failed",
                        progress_stage="failed",
                        finished_at=now_iso(),
                        error_json=json.dumps(err_payload, ensure_ascii=False),
                    )
                except Exception:
                    log.exception("Failed to record AppException state for job %s", job_id)
            except Exception:
                log.exception("Background job %s failed with unexpected error", job_id)
                err_payload = {
                    "error": "internal_error",
                    "message": "Background job failed.",
                    "status": 500,
                }
                try:
                    self._update_job_db(
                        captured_db_path,
                        job_id,
                        tenant_id,
                        status="failed",
                        progress_stage="failed",
                        finished_at=now_iso(),
                        error_json=json.dumps(err_payload, ensure_ascii=False),
                    )
                except Exception:
                    log.exception("Failed to record unexpected failure for job %s", job_id)
            finally:
                if reservation_id:
                    try:
                        rate_limiter.release_reservation(reservation_id)
                    except Exception:
                        log.exception("Failed to release quota reservation %s for job %s", reservation_id, job_id)
                reset_tenant_context(tok)

        return self._executor.submit(_worker)

    def stream_events(
        self,
        job_id: str,
        *,
        tenant_id: str,
        poll_interval: float = 0.2,
        keepalive_seconds: float = 15.0,
        max_duration: float = 180.0,
    ) -> Iterator[str]:
        """Yield SSE frames for job status changes, keepalives, and terminal completion/failure."""
        captured_db_path = settings.DB_PATH
        start = time.monotonic()
        last_sent = start
        last_state: Optional[tuple] = None

        while True:
            job = self.get_job(job_id, tenant_id=tenant_id, db_path=captured_db_path)
            if job is None:
                payload = json.dumps({"error": "not_found", "message": "Job not found", "status": 404})
                yield f"event: failed\ndata: {payload}\n\n"
                return

            state_key = (job["status"], job["progress_stage"])
            if job["status"] in ("succeeded", "failed"):
                event_name = "completed" if job["status"] == "succeeded" else "failed"
                yield f"event: {event_name}\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                return

            now = time.monotonic()
            if state_key != last_state:
                status_payload = json.dumps({
                    "job_id": job["id"],
                    "status": job["status"],
                    "progress_stage": job["progress_stage"],
                })
                yield f"event: status\ndata: {status_payload}\n\n"
                last_state = state_key
                last_sent = now
            elif now - last_sent >= keepalive_seconds:
                yield ": keepalive\n\n"
                last_sent = now

            if now - start >= max_duration:
                timeout_payload = json.dumps({"job_id": job["id"], "status": job["status"], "message": "Stream timeout"})
                yield f"event: timeout\ndata: {timeout_payload}\n\n"
                return

            time.sleep(poll_interval)


job_manager = JobManager()
atexit.register(job_manager.shutdown)
