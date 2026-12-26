# Assay on AWS (ECS Fargate + RDS PostgreSQL 16 + ElastiCache Redis 7 + Amazon Bedrock)

Consumes the exact same immutable container image (`var.container_image`) proven on Oracle VPS, switching only environment configuration (`LLM_PROVIDER=aws_bedrock`, `DATABASE_URL`, `REDIS_URL`, `OTEL_EXPORTER_OTLP_ENDPOINT`).

## Security Defaults
- RDS PostgreSQL (`publicly_accessible = false`, `storage_encrypted = true`, private subnets only).
- ElastiCache Redis (`at_rest_encryption_enabled = true`, `transit_encryption_enabled = true`, private subnets only).
- ECS Fargate non-root (`1001:1001`), `readonlyRootFilesystem = true`, IAM Task Role scoped strictly to `bedrock:InvokeModel*`.
- All runtime secrets sourced from AWS Secrets Manager (`DATABASE_URL`, `REDIS_URL`, `ADMIN_PASSWORD`).
- ALB HTTPS TLS 1.3 + `/readyz` target group health checks.
