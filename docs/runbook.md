# Assay / Marketing OS — Oracle Cloud Always Free ARM64 Production Runbook

Target footprint: **Oracle Cloud Infrastructure (OCI) Always Free Ampere A1 (`2 OCPUs`, `12 GB RAM`, `$0/month`)** running `docker-compose.prod.yml` (`caddy`, `api`, `worker`, `postgres:16 + pgvector`, `redis:7-alpine`).

## 1. Initial Provisioning (One-Time)
1. Provision an OCI Ampere A1 Ubuntu 24.04 ARM64 VM (`2 OCPUs`, `12 GB RAM`, `50 GB` boot volume).
2. Open OCI VCN Security List ingress **only** on TCP `80`, `443`, and restricted SSH `22`. Never expose `5432`, `6379`, or `10000` publicly.
3. Install Docker Engine + Compose plugin and create `/opt/assay`.
4. Copy `docker-compose.prod.yml`, `Caddyfile`, `scripts/backup_pg.sh`, and `scripts/restore_pg.sh` into `/opt/assay`.
5. Create `/opt/assay/.env` (`chmod 600 .env`) with strong secrets:
   ```dotenv
   APP_DOMAIN=assay.example.com
   APP_IMAGE=ghcr.io/namm9an/marketing-os:latest
   POSTGRES_DB=assay
   POSTGRES_USER=assay
   POSTGRES_PASSWORD=<generate-32-char-random>
   REDIS_PASSWORD=<generate-32-char-random>
   ADMIN_USER=admin
   ADMIN_PASSWORD=<generate-strong-password>
   REVIEWER_USER=cmo
   REVIEWER_PASSWORD=<generate-strong-password>
   GEMINI_API_KEY=<your-key>
   ALLOWED_ORIGINS=https://assay.example.com
   EMBEDDING_PROVIDER=gemini
   # Optional off-host OCI Object Storage (Always Free 20 GB bucket via S3 compatibility API)
   OCI_NAMESPACE=<tenancy-namespace>
   OCI_REGION=ap-mumbai-1
   OCI_BACKUP_BUCKET=assay-pg-backups
   AWS_ACCESS_KEY_ID=<oci-customer-secret-key-id>
   AWS_SECRET_ACCESS_KEY=<oci-customer-secret-key>
   ```

## 2. First Start & Optional SQLite Migration
```bash
cd /opt/assay
docker compose -f docker-compose.prod.yml pull
docker compose -f docker-compose.prod.yml up -d postgres redis
# Wait until healthy, then run migrations & bootstrap via API container:
docker compose -f docker-compose.prod.yml up -d api worker caddy
```
To import historical clean data from SQLite:
```bash
python tools/migrate_sqlite_to_pg.py --sqlite-path app/data/marketing_os.db --pg-url "$DATABASE_URL" --dry-run
python tools/migrate_sqlite_to_pg.py --sqlite-path app/data/marketing_os.db --pg-url "$DATABASE_URL"
```

## 3. Standard Release & Deploy
1. Automated CD (`.github/workflows/deploy.yml`) builds `linux/arm64`, pushes an immutable SHA tag to GHCR, runs `alembic upgrade head && python -m app.db.bootstrap`, restarts `api` + `worker`, and verifies `/readyz` returns `200`.
2. Manual deploy:
   ```bash
   export APP_IMAGE=ghcr.io/namm9an/marketing-os:<commit-sha>
   docker compose -f docker-compose.prod.yml pull api worker
   docker compose -f docker-compose.prod.yml run --rm api sh -c "alembic upgrade head && python -m app.db.bootstrap"
   docker compose -f docker-compose.prod.yml up -d --no-build api worker
   ```

## 4. Rollback
If `/readyz` fails after deploy:
```bash
export APP_IMAGE=ghcr.io/namm9an/marketing-os:<previous-good-sha>
docker compose -f docker-compose.prod.yml up -d --no-build api worker
```
If a schema migration caused the failure, roll back **app code first** (so live workers stop referencing dropped columns) and then roll back the migration explicitly:
```bash
docker compose -f docker-compose.prod.yml run --rm api alembic downgrade -1
```

## 5. Automated Daily Backups (OCI Object Storage Always Free 20 GB)
Install a daily host cron (`0 3 * * *` UTC):
```cron
0 3 * * * DOCKER_COMPOSE_FILE=/opt/assay/docker-compose.prod.yml BACKUP_DIR=/opt/assay/backups /opt/assay/scripts/backup_pg.sh >> /var/log/assay-backup.log 2>&1
```

## 6. Monthly Restore Drill (Non-Destructive)
```bash
createdb -h postgres -U assay assay_restore_drill
scripts/restore_pg.sh /opt/assay/backups/assay_assay_<timestamp>.dump --target-db assay_restore_drill
psql -h postgres -U assay -d assay_restore_drill -c "SELECT count(*) FROM knowledge_units;"
dropdb -h postgres -U assay assay_restore_drill
```

## 7. Troubleshooting
- **Liveness vs readiness:** `/healthz` checks Gunicorn only (`200`); `/readyz` checks PostgreSQL schema + Redis `PING` (`503` if either is down).
- **Orphaned async jobs after worker crash:** Restarting `worker` automatically invokes `recover_orphaned_jobs()`, moving stuck items from `assay:jobs:processing` back to `assay:jobs:queue`.
- **Memory headroom on 12 GB VPS:** Caps sum to ~9 GB (`postgres 4g`, `api 2g`, `worker 2g`, `redis 768m`, `caddy 256m`), leaving ~3 GB for OS page cache and burst spikes. Redis uses `noeviction` so active sessions, quotas, and queued jobs are never silently dropped.

## 8. Observability, Tracing & Alerting
- **Structured JSON logging:** Set `LOG_LEVEL` (default `INFO`). All logs emit redacted single-line JSON to `stdout` with `request_id`, `trace_id`, `span_id`, `tenant_id`, and `user_id`.
- **OpenTelemetry & LLM tracing:**
  - Set `OTEL_ENABLED=true` and `OTEL_EXPORTER_OTLP_ENDPOINT` (plus optional `OTEL_EXPORTER_OTLP_HEADERS`) to export W3C-correlated HTTP, LangGraph, DB, Redis, `httpx`, and `gen_ai.*` spans to Jaeger, Tempo, Honeycomb, or Grafana Cloud.
  - Set `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` (LangFuse v4) and/or `LANGSMITH_TRACING=true` + `LANGSMITH_API_KEY` (LangSmith) for graph callbacks and per-call LLM generation events.
- **Prometheus `/metrics`:**
  - Blocked at the public edge in `Caddyfile` (`respond @metrics 403`).
  - Internally protected by `METRICS_AUTH_TOKEN` (`Authorization: Bearer <token>`). When unset, only direct loopback requests (without forwarded headers) or authenticated `admin` sessions are permitted.
  - Exposes bounded-label metrics: `assay_http_requests_total`, `assay_http_request_errors_total`, `assay_http_request_duration_seconds`, `assay_llm_tokens_total`, `assay_llm_cost_usd_total`, `assay_quota_exhausted_total`, `assay_grounding_checks_total`, and `assay_grounding_rejected_claims_total`.
- **Automated cron alert check (`scripts/alert_check.py`):**
  ```cron
  */5 * * * * METRICS_AUTH_TOKEN=<token> ALERT_WEBHOOK_URL=<webhook> python3 /opt/assay/scripts/alert_check.py --base-url http://127.0.0.1:10000 >> /var/log/assay-alerts.log 2>&1
  ```
  Default thresholds:
  - `/readyz != 200` -> `page`
  - HTTP 5xx rate `> 5%` (min 10 requests) -> `page`
  - HTTP p95 bucket `> 5.0s` (min 10 requests) -> `page`
  - Grounding reject rate `> 20%` (min 5 checks) -> `warn`
  - Quota exhausted total `> 50` -> `warn`
