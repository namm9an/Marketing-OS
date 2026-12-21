"""Gunicorn multi-worker gthread configuration for Oracle VPS (2 OCPUs / 12 GB RAM)."""

import os

bind = f"0.0.0.0:{os.environ.get('PORT') or '10000'}"
workers = int(os.environ.get("WEB_CONCURRENCY") or "2")
worker_class = "gthread"
threads = int(os.environ.get("GUNICORN_THREADS") or "8")
timeout = int(os.environ.get("GUNICORN_TIMEOUT") or "120")
graceful_timeout = 15
keepalive = 5
max_requests = 2000
max_requests_jitter = 200
accesslog = None
errorlog = "-"
