output "container_app_fqdn" {
  value       = azurerm_container_app.api.ingress[0].fqdn
  description = "HTTPS Container App FQDN."
}

output "postgres_fqdn" {
  value       = azurerm_postgresql_flexible_server.postgres.fqdn
  description = "Private Azure PostgreSQL Flexible Server FQDN."
}

output "redis_hostname" {
  value       = azurerm_redis_cache.redis.hostname
  description = "Private Azure Cache for Redis TLS hostname."
}

output "managed_identity_client_id" {
  value       = azurerm_user_assigned_identity.api.client_id
  description = "User-Assigned Entra Managed Identity client ID for Azure AI Foundry."
}
