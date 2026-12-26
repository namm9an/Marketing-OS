variable "project_name" {
  type        = string
  default     = "assay"
  description = "Workload name prefix."
}

variable "aws_region" {
  type        = string
  default     = "us-east-1"
  description = "AWS region for ECS Fargate, RDS, ElastiCache, and Bedrock."
}

variable "container_image" {
  type        = string
  description = "Immutable container image digest/tag shared identically across Oracle VPS, AWS, Azure, and GCP."
}

variable "vpc_id" {
  type        = string
  description = "Existing VPC ID."
}

variable "public_subnet_ids" {
  type        = list(string)
  description = "Public subnet IDs for the HTTPS Application Load Balancer."
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnet IDs for ECS tasks, RDS PostgreSQL, and ElastiCache Redis."
}

variable "acm_certificate_arn" {
  type        = string
  description = "ACM TLS certificate ARN attached to the HTTPS ALB listener."
}

variable "allowed_origins" {
  type        = string
  description = "Comma-separated HTTPS CORS origins."
}

variable "bedrock_model_id" {
  type        = string
  default     = "anthropic.claude-3-5-sonnet-20241022-v2:0"
  description = "Amazon Bedrock model or inference profile ID."
}

variable "otel_exporter_otlp_endpoint" {
  type        = string
  default     = ""
  description = "OTLP HTTP endpoint (e.g., AWS Distro for OpenTelemetry collector)."
}

variable "redis_auth_token_secret_arn" {
  type        = string
  description = "AWS Secrets Manager ARN storing ElastiCache Redis auth token."
}

variable "admin_password_secret_arn" {
  type        = string
  description = "AWS Secrets Manager ARN storing bootstrap ADMIN_PASSWORD."
}

variable "database_url_secret_arn" {
  type        = string
  description = "AWS Secrets Manager ARN storing runtime DATABASE_URL."
}

variable "redis_url_secret_arn" {
  type        = string
  description = "AWS Secrets Manager ARN storing runtime REDIS_URL."
}

variable "trusted_proxy_cidr" {
  type        = string
  default     = "10.0.1.0/24"
  description = "ALB subnet CIDR trusted for X-Forwarded-For."
}
