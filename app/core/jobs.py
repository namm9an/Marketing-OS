"""
Async Job Manager supporting PostgreSQL/SQLite persistence, bounded ThreadPoolExecutor,
Redis 7 reliable queue dispatch, and Redis Pub/Sub SSE streaming.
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
from app.core.otel import inject_trace_headers
from app.core.primitives import new_id, now_iso
from app.core.rate_limiter import rate_limiter
from app.db.backend import DB_ERRORS, get_pg_connection, is_postgres, iso_str, safe_json_loads
from app.db.database import init_db, retry_on_locked, safe_rollback as _safe_rollback
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled
from app.services.llm_service import quota_reservation_scope, redact_credentials

log = logging.getLogger(__name__)

REDIS_JOBS_QUEUE = "assay:jobs:queue"
REDIS_JOBS_PROCESSING = "assay:jobs:processing"
REDIS_JOB_EVENTS_PREFIX = "assay:jobs:events:"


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


def _decode_job(row: Any) -> Dict[str, Any]:
    job = dict(row)
    job["created_at"] = iso_str(job.get("created_at"))
    job["started_at"] = iso_str(job.get("started_at"))
    job["finished_at"] = iso_str(job.get("finished_at"))
    res_raw = job.pop("result_json", None)
    err_raw = job.pop("error_json", None)
    job["result"] = safe_json_loads(res_raw, None)
    job["error"] = safe_json_loads(err_raw, None)
    return job


def _publish_job_event(job: Dict[str, Any]) -> None:
    if not is_redis_enabled():
        return
    try:
        client = get_redis_client()
        client.publish(f"{REDIS_JOB_EVENTS_PREFIX}{job['id']}", json.dumps(job, ensure_ascii=False))
    except REDIS_ERRORS:
        log.debug("Ignoring Redis job event publish error for %s", job.get("id"), exc_info=True)


class JobManager:
    """Manages async 202 Accepted workflow jobs backed by Postgres/SQLite and optional Redis queue."""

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
        conn = get_pg_connection() if is_postgres() else _connect_path(db_path)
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
            job = self._create_job_db(settings.DB_PATH, job_id, tenant_id, user_id, username, job_type, time.time())
            _publish_job_event(job)
            return job
        except DB_ERRORS as exc:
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
    ) -> Optional[Dict[str, Any]]:
        use_pg = is_postgres()
        if not use_pg and not db_path.is_file():
            return None
        conn = get_pg_connection() if use_pg else _connect_path(db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE jobs SET status = ?, progress_stage = ?, "
                "started_at = COALESCE(?, started_at), finished_at = COALESCE(?, finished_at), "
                "result_json = COALESCE(?, result_json), error_json = COALESCE(?, error_json), "
                "updated_at = ? WHERE id = ? AND tenant_id = ?",
                (status, progress_stage, started_at, finished_at, result_json, error_json, time.time(), job_id, tenant_id),
            )
            row = conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND tenant_id = ?",
                (job_id, tenant_id),
            ).fetchone()
            conn.execute("COMMIT")
            return _decode_job(row) if row is not None else None
        except Exception:
            _safe_rollback(conn)
            raise
        finally:
            conn.close()

    def update_job(
        self,
        job_id: str,
        tenant_id: str,
        *,
        status: str,
        progress_stage: str,
        started_at: Optional[str] = None,
        finished_at: Optional[str] = None,
        result: Optional[Dict[str, Any]] = None,
        error: Optional[Dict[str, Any]] = None,
        db_path: Optional[Path] = None,
    ) -> Optional[Dict[str, Any]]:
        target = db_path or settings.DB_PATH
        res_json = json.dumps(_redact_obj(result), ensure_ascii=False) if result is not None else None
        err_json = json.dumps(_redact_obj(error), ensure_ascii=False) if error is not None else None
        updated = self._update_job_db(
            target,
            job_id,
            tenant_id,
            status=status,
            progress_stage=progress_stage,
            started_at=started_at,
            finished_at=finished_at,
            result_json=res_json,
            error_json=err_json,
        )
        if updated is not None:
            _publish_job_event(updated)
        return updated

    @retry_on_locked()
    def _get_job_db(self, target: Path, job_id: str, tenant_id: str) -> Optional[Dict[str, Any]]:
        if is_postgres():
            conn = get_pg_connection(timeout=5.0)
            try:
                row = conn.execute(
                    "SELECT * FROM jobs WHERE id = ? AND tenant_id = ?",
                    (job_id, tenant_id),
                ).fetchone()
                return _decode_job(row) if row is not None else None
            finally:
                conn.close()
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
        if not is_postgres() and not target.is_file():
            return None
        try:
            return self._get_job_db(target, job_id, tenant_id)
        except DB_ERRORS as exc:
            log.exception("Failed to read async job record")
            raise PersistenceError("Job store unavailable") from exc

    def should_use_redis_queue(self) -> bool:
        mode = (settings.JOB_EXECUTION_MODE or "auto").strip().lower()
        return mode == "redis" and is_redis_enabled()

    def enqueue_redis_job(
        self,
        job_id: str,
        *,
        job_type: str,
        payload_spec: Dict[str, Any],
        tenant_id: str,
        tenant_name: str,
        tenant_industry: str,
        user_id: Optional[str],
        username: Optional[str],
        role: Optional[str],
        reservation_id: Optional[str] = None,
        deadline_seconds: Optional[float] = None,
        request_id: Optional[str] = None,
    ) -> None:
        """Push a serializable job descriptor onto the Redis reliable queue."""
        eff_deadline = deadline_seconds if deadline_seconds is not None else settings.ASYNC_JOB_DEADLINE_SECONDS
        eff_req_id = request_id or (payload_spec.get("request_id") if isinstance(payload_spec, dict) else None)
        traceparent = inject_trace_headers().get("traceparent")
        envelope = {
            "job_id": job_id,
            "job_type": job_type,
            "payload_spec": payload_spec,
            "tenant_id": tenant_id,
            "tenant_name": tenant_name,
            "tenant_industry": tenant_industry,
            "user_id": user_id,
            "username": username,
            "role": role,
            "reservation_id": reservation_id,
            "deadline_seconds": float(eff_deadline),
            "request_id": eff_req_id,
            "traceparent": traceparent,
            "enqueued_at": time.time(),
        }
        try:
            client = get_redis_client()
            client.lpush(REDIS_JOBS_QUEUE, json.dumps(envelope, ensure_ascii=False))
        except REDIS_ERRORS as exc:
            log.exception("Failed to enqueue job %s to Redis", job_id)
            raise PersistenceError("Job queue unavailable") from exc

    def execute_job_callable(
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
        db_path: Optional[Path] = None,
    ) -> None:
        """Run one job with full tenant, quota, deadline, and error persistence semantics."""
        target = db_path or settings.DB_PATH
        eff_deadline = deadline_seconds if deadline_seconds is not None else settings.ASYNC_JOB_DEADLINE_SECONDS
        tok = set_tenant_context(
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            tenant_industry=tenant_industry,
            user_id=user_id,
            username=username,
            role=role,
        )
        try:
            existing = self.get_job(job_id, tenant_id=tenant_id, db_path=target)
            if existing is not None and existing.get("status") in ("succeeded", "failed"):
                log.info("Skipping duplicate execution of terminal job %s (status=%s)", job_id, existing["status"])
                return
            self.update_job(
                job_id,
                tenant_id,
                status="running",
                progress_stage="running",
                started_at=now_iso(),
                db_path=target,
            )
            with request_deadline(eff_deadline), quota_reservation_scope(reservation_id):
                result = fn()
            self.update_job(
                job_id,
                tenant_id,
                status="succeeded",
                progress_stage="completed",
                finished_at=now_iso(),
                result=result,
                db_path=target,
            )
        except AppException as exc:
            err_payload: Dict[str, Any] = {
                "error": exc.error_code,
                "message": redact_credentials(str(exc)),
                "status": exc.status_code,
            }
            if exc.retry_after is not None:
                err_payload["retry_after"] = exc.retry_after
            try:
                self.update_job(
                    job_id,
                    tenant_id,
                    status="failed",
                    progress_stage="failed",
                    finished_at=now_iso(),
                    error=err_payload,
                    db_path=target,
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
                self.update_job(
                    job_id,
                    tenant_id,
                    status="failed",
                    progress_stage="failed",
                    finished_at=now_iso(),
                    error=err_payload,
                    db_path=target,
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
        return self._executor.submit(
            self.execute_job_callable,
            job_id,
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            tenant_industry=tenant_industry,
            user_id=user_id,
            username=username,
            role=role,
            fn=fn,
            reservation_id=reservation_id,
            deadline_seconds=deadline_seconds,
            db_path=captured_db_path,
        )

    def stream_events(
        self,
        job_id: str,
        *,
        tenant_id: str,
        poll_interval: float = 0.2,
        keepalive_seconds: float = 15.0,
        max_duration: float = 180.0,
    ) -> Iterator[str]:
        """Yield SSE frames for job status changes (Redis Pub/Sub when enabled, else DB poll)."""
        captured_db_path = settings.DB_PATH
        start = time.monotonic()
        last_sent = start
        last_state: Optional[tuple] = None

        pubsub = None
        if is_redis_enabled():
            try:
                client = get_redis_client()
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(f"{REDIS_JOB_EVENTS_PREFIX}{job_id}")
            except REDIS_ERRORS:
                pubsub = None

        try:
            # Query DB once right after subscribe() to avoid missing transitions before subscription.
            job = self.get_job(job_id, tenant_id=tenant_id, db_path=captured_db_path)
            if job is None:
                payload = json.dumps({"error": "not_found", "message": "Job not found", "status": 404})
                yield f"event: failed\ndata: {payload}\n\n"
                return
            if job["status"] in ("succeeded", "failed"):
                event_name = "completed" if job["status"] == "succeeded" else "failed"
                yield f"event: {event_name}\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                return
            last_state = (job["status"], job["progress_stage"])
            yield f"event: status\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
            last_sent = time.monotonic()

            while True:
                now = time.monotonic()
                if now - start >= max_duration:
                    payload = json.dumps({"error": "timeout", "message": "Event stream timed out", "status": 504})
                    yield f"event: failed\ndata: {payload}\n\n"
                    return

                if pubsub is not None:
                    try:
                        msg = pubsub.get_message(timeout=1.0)
                        if msg and msg.get("data"):
                            evt_job = safe_json_loads(msg["data"], None)
                            if isinstance(evt_job, dict) and evt_job.get("tenant_id") == tenant_id:
                                state_key = (evt_job.get("status"), evt_job.get("progress_stage"))
                                if evt_job.get("status") in ("succeeded", "failed"):
                                    event_name = "completed" if evt_job["status"] == "succeeded" else "failed"
                                    yield f"event: {event_name}\ndata: {json.dumps(evt_job, ensure_ascii=False)}\n\n"
                                    return
                                if state_key != last_state:
                                    yield f"event: status\ndata: {json.dumps(evt_job, ensure_ascii=False)}\n\n"
                                    last_state = state_key
                                    last_sent = time.monotonic()
                                continue
                    except REDIS_ERRORS:
                        try:
                            pubsub.close()
                        except Exception:
                            pass
                        pubsub = None
                else:
                    time.sleep(poll_interval)
                    job = self.get_job(job_id, tenant_id=tenant_id, db_path=captured_db_path)
                    if job is None:
                        payload = json.dumps({"error": "not_found", "message": "Job not found", "status": 404})
                        yield f"event: failed\ndata: {payload}\n\n"
                        return
                    if job["status"] in ("succeeded", "failed"):
                        event_name = "completed" if job["status"] == "succeeded" else "failed"
                        yield f"event: {event_name}\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                        return
                    state_key = (job["status"], job["progress_stage"])
                    if state_key != last_state:
                        yield f"event: status\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                        last_state = state_key
                        last_sent = time.monotonic()
                        continue

                now = time.monotonic()
                if now - last_sent >= keepalive_seconds:
                    yield ": keepalive\n\n"
                    last_sent = now
                    if pubsub is not None:
                        # One periodic DB check guards against missed Pub/Sub events.
                        job = self.get_job(job_id, tenant_id=tenant_id, db_path=captured_db_path)
                        if job and job["status"] in ("succeeded", "failed"):
                            event_name = "completed" if job["status"] == "succeeded" else "failed"
                            yield f"event: {event_name}\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                            return
        finally:
            if pubsub is not None:
                try:
                    pubsub.unsubscribe()
                    pubsub.close()
                except Exception:
                    pass


job_manager = JobManager(max_workers=4)
atexit.register(job_manager.shutdown)
