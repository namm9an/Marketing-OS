# Assay on GCP (Cloud Run v2 + Cloud SQL PostgreSQL 16 + Memorystore Redis 7 + Vertex AI)

Consumes the exact same immutable container image (`var.container_image`) proven on Oracle VPS, switching only environment configuration (`LLM_PROVIDER=vertex_ai`, `DATABASE_URL`, `REDIS_URL`, `OTEL_EXPORTER_OTLP_ENDPOINT`).

## Security Defaults
- Cloud SQL PostgreSQL 16 (`ipv4_enabled = false`, private VPC only, `ssl_mode = "ENCRYPTED_ONLY"`, PITR backups enabled).
- Memorystore Redis 7 (`auth_enabled = true`, `transit_encryption_mode = "SERVER_AUTHENTICATION"`, private VPC only).
- Dedicated Cloud Run Service Account with least-privilege `roles/aiplatform.user` + `roles/cloudsql.client` + scoped Secret Manager access (zero static service account keys or consumer Gemini API keys).
- Cloud Run v2 `/readyz` startup probe and `/healthz` liveness probe.
