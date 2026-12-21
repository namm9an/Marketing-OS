"""Standalone Redis reliable-queue worker for Assay async jobs (`python -m app.worker`)."""

from __future__ import annotations

import json
import logging
import signal
import sys
import time
from typing import Any, Callable, Dict

from app.core.jobs import REDIS_JOBS_PROCESSING, REDIS_JOBS_QUEUE, job_manager
from app.core.schemas import DigestResponseSchema, RunResponseSchema, TriageOutputSchema
from app.core.social_schemas import SocialContentResponseSchema
from app.db.bootstrap import bootstrap
from app.db.redis_client import REDIS_ERRORS, get_redis_client, is_redis_enabled
from app.graph.digest import run_digest
from app.graph.social_content import run_social_content
from app.graph.triage import run_triage
from app.graph.workflow import swarm_engine

log = logging.getLogger(__name__)

_SHUTDOWN = False


def _handle_signal(signum, _frame) -> None:
    global _SHUTDOWN
    log.info("Received signal %s; shutting down worker after current job", signum)
    _SHUTDOWN = True


def _run_handler(job_type: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    if job_type == "run":
        res = swarm_engine.run(**payload)
        RunResponseSchema.model_validate(res)
        return res
    if job_type == "triage":
        res = run_triage(**payload)
        TriageOutputSchema.model_validate(res)
        return res
    if job_type == "digest":
        res = run_digest(**payload)
        DigestResponseSchema.model_validate(res)
        return res
    if job_type == "social_content":
        goal = payload["goal"]
        kwargs = {k: v for k, v in payload.items() if k != "goal"}
        res = run_social_content(goal, **kwargs)
        SocialContentResponseSchema.model_validate(res)
        return res
    raise ValueError(f"Unsupported async job type: {job_type!r}")


def recover_orphaned_jobs() -> int:
    """Re-queue any in-flight jobs left in the Redis processing list after a worker crash."""
    client = get_redis_client()
    recovered = 0
    while True:
        raw = client.lmove(REDIS_JOBS_PROCESSING, REDIS_JOBS_QUEUE, src="RIGHT", dest="LEFT")
        if not raw:
            break
        recovered += 1
    if recovered:
        log.warning("Re-queued %d orphaned async job(s) from %s", recovered, REDIS_JOBS_PROCESSING)
    return recovered


def process_one_job(
    timeout: float = 2.0,
    handler: Callable[[str, Dict[str, Any]], Dict[str, Any]] = _run_handler,
) -> bool:
    """Pop and execute one job from the Redis reliable queue; returns True if a job ran."""
    client = get_redis_client()
    raw = client.blmove(REDIS_JOBS_QUEUE, REDIS_JOBS_PROCESSING, timeout=timeout, src="RIGHT", dest="LEFT")
    if not raw:
        return False
    try:
        envelope = json.loads(raw)
        job_id = envelope["job_id"]
        job_type = envelope["job_type"]
        payload_spec = envelope.get("payload_spec") or {}
        tenant_id = envelope["tenant_id"]
        job_manager.execute_job_callable(
            job_id,
            tenant_id=tenant_id,
            tenant_name=envelope.get("tenant_name") or "",
            tenant_industry=envelope.get("tenant_industry") or "",
            user_id=envelope.get("user_id"),
            username=envelope.get("username"),
            role=envelope.get("role"),
            fn=lambda: handler(job_type, payload_spec),
            reservation_id=envelope.get("reservation_id"),
            deadline_seconds=envelope.get("deadline_seconds"),
        )
    except Exception:
        log.exception("Failed processing Redis job envelope")
    finally:
        client.lrem(REDIS_JOBS_PROCESSING, 1, raw)
    return True


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not is_redis_enabled():
        log.error("REDIS_URL must be configured to run app.worker")
        return 1
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    bootstrap()
    recover_orphaned_jobs()
    log.info("Assay Redis worker started; listening on %s", REDIS_JOBS_QUEUE)
    backoff = 1.0
    while not _SHUTDOWN:
        try:
            process_one_job(timeout=2.0)
            backoff = 1.0
        except REDIS_ERRORS as exc:
            log.warning("Transient Redis error in worker loop (%s); backing off %.1fs", type(exc).__name__, backoff)
            time.sleep(backoff)
            backoff = min(5.0, backoff * 2.0)
    log.info("Assay Redis worker exited cleanly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
