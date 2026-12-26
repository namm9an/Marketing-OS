variable "project_name" {
  type        = string
  default     = "assay"
  description = "Workload name prefix."
}

variable "location" {
  type        = string
  default     = "eastus2"
  description = "Azure region."
}

variable "resource_group_name" {
  type        = string
  description = "Target Azure Resource Group name."
}

variable "container_image" {
  type        = string
  description = "Immutable container image digest/tag shared identically across Oracle VPS, AWS, Azure, and GCP."
}

variable "vnet_id" {
  type        = string
  description = "Existing Azure Virtual Network resource ID."
}

variable "container_apps_subnet_id" {
  type        = string
  description = "Delegated subnet ID for Azure Container Apps Environment."
}

variable "postgres_subnet_id" {
  type        = string
  description = "Delegated subnet ID for private PostgreSQL Flexible Server."
}

variable "redis_subnet_id" {
  type        = string
  description = "Private VNet subnet ID for Azure Cache for Redis Premium."
}

variable "key_vault_id" {
  type        = string
  description = "Azure Key Vault resource ID scoped for Key Vault Secrets User role assignment."
}

variable "postgres_private_dns_zone_id" {
  type        = string
  description = "Private DNS zone ID for PostgreSQL Flexible Server."
}

variable "allowed_origins" {
  type        = string
  description = "Comma-separated HTTPS CORS origins."
}

variable "azure_foundry_endpoint" {
  type        = string
  description = "HTTPS Azure AI Foundry Model Inference endpoint."
}

variable "azure_foundry_deployment" {
  type        = string
  default     = "gpt-4o-mini"
  description = "Azure AI Foundry model deployment name."
}

variable "ai_foundry_resource_id" {
  type        = string
  description = "Azure AI Services / Foundry resource ID scoped for Managed Identity role assignment."
}

variable "otel_exporter_otlp_endpoint" {
  type        = string
  default     = ""
  description = "OTLP HTTP endpoint for Azure Monitor OpenTelemetry ingestion."
}

variable "database_url_key_vault_secret_id" {
  type        = string
  description = "Azure Key Vault secret ID holding runtime DATABASE_URL."
}

variable "redis_url_key_vault_secret_id" {
  type        = string
  description = "Azure Key Vault secret ID holding runtime REDIS_URL."
}

variable "admin_password_key_vault_secret_id" {
  type        = string
  description = "Azure Key Vault secret ID holding bootstrap ADMIN_PASSWORD."
}

variable "postgres_admin_password" {
  type        = string
  sensitive   = true
  description = "PostgreSQL Flexible Server bootstrap admin password (supply via Key Vault / TF_VAR, never commit)."
}

variable "trusted_proxy_cidr" {
  type        = string
  default     = "10.0.1.0/24"
  description = "Ingress subnet CIDR trusted for X-Forwarded-For from Container Apps Envoy ingress."
}
