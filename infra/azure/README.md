# Assay on Azure (Container Apps + Azure PostgreSQL Flexible Server + Azure Cache for Redis + AI Foundry)

Consumes the exact same immutable container image (`var.container_image`) proven on Oracle VPS, switching only environment configuration (`LLM_PROVIDER=azure_foundry`, `DATABASE_URL`, `REDIS_URL`, `OTEL_EXPORTER_OTLP_ENDPOINT`).

## Security Defaults
- Azure PostgreSQL Flexible Server 16 (`public_network_access_enabled = false`, `require_secure_transport = ON`, `VECTOR` extension enabled).
- Azure Cache for Redis (`non_ssl_port_enabled = false`, `minimum_tls_version = "1.2"`, `public_network_access_enabled = false`).
- Container App HTTPS ingress (`allow_insecure_connections = false`), `/healthz` liveness + `/readyz` readiness probes.
- User-Assigned Entra Managed Identity with least-privilege `Cognitive Services OpenAI User` role (zero static Foundry API keys) and Azure Key Vault secret references.
