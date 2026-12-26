variable "project_name" {
  type        = string
  default     = "assay"
  description = "Workload name prefix."
}

variable "gcp_project_id" {
  type        = string
  description = "GCP Project ID."
}

variable "gcp_region" {
  type        = string
  default     = "us-central1"
  description = "GCP region for Cloud Run, Cloud SQL, Memorystore, and Vertex AI."
}

variable "container_image" {
  type        = string
  description = "Immutable container image digest/tag shared identically across Oracle VPS, AWS, Azure, and GCP."
}

variable "vpc_network_id" {
  type        = string
  description = "VPC network self-link or ID for private Cloud SQL and Memorystore connectivity."
}

variable "vpc_subnet_id" {
  type        = string
  description = "VPC subnet ID for Cloud Run Direct VPC egress."
}

variable "allowed_origins" {
  type        = string
  description = "Comma-separated HTTPS CORS origins."
}

variable "otel_exporter_otlp_endpoint" {
  type        = string
  default     = ""
  description = "OTLP HTTP endpoint (e.g., Cloud Trace / OTel Collector)."
}

variable "database_url_secret_id" {
  type        = string
  description = "GCP Secret Manager secret ID holding runtime DATABASE_URL."
}

variable "redis_url_secret_id" {
  type        = string
  description = "GCP Secret Manager secret ID holding runtime REDIS_URL."
}

variable "admin_password_secret_id" {
  type        = string
  description = "GCP Secret Manager secret ID holding bootstrap ADMIN_PASSWORD."
}

variable "secret_version" {
  type        = string
  default     = "1"
  description = "Pinned Secret Manager version mounted into Cloud Run (never 'latest')."
}

variable "trusted_proxy_cidr" {
  type        = string
  default     = "169.254.0.0/16"
  description = "Trusted reverse-proxy CIDR for X-Forwarded-For behind Cloud Run / GCLB."
}
