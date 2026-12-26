locals {
  common_tags = {
    project     = var.project_name
    managed_by  = "terraform"
    environment = "production"
  }
}

resource "azurerm_log_analytics_workspace" "main" {
  name                = "${var.project_name}-logs"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  tags                = local.common_tags
}

resource "azurerm_user_assigned_identity" "api" {
  name                = "${var.project_name}-api-mi"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = local.common_tags
}

resource "azurerm_role_assignment" "foundry_user" {
  scope                = var.ai_foundry_resource_id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_role_assignment" "key_vault_secrets_user" {
  scope                = var.key_vault_id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.api.principal_id
}

resource "azurerm_postgresql_flexible_server" "postgres" {
  name                          = "${var.project_name}-postgres"
  resource_group_name           = var.resource_group_name
  location                      = var.location
  version                       = "16"
  delegated_subnet_id           = var.postgres_subnet_id
  private_dns_zone_id           = var.postgres_private_dns_zone_id
  public_network_access_enabled = false
  administrator_login           = "assay"
  administrator_password        = var.postgres_admin_password
  sku_name                      = "GP_Standard_D2s_v3"
  storage_mb                    = 65536
  backup_retention_days         = 7
  tags                          = local.common_tags
}

resource "azurerm_postgresql_flexible_server_configuration" "require_ssl" {
  name      = "require_secure_transport"
  server_id = azurerm_postgresql_flexible_server.postgres.id
  value     = "ON"
}

resource "azurerm_postgresql_flexible_server_configuration" "pgvector" {
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.postgres.id
  value     = "VECTOR"
}

resource "azurerm_redis_cache" "redis" {
  name                          = "${var.project_name}-redis"
  location                      = var.location
  resource_group_name           = var.resource_group_name
  capacity                      = 1
  family                        = "P"
  sku_name                      = "Premium"
  subnet_id                     = var.redis_subnet_id
  non_ssl_port_enabled          = false
  minimum_tls_version           = "1.2"
  public_network_access_enabled = false
  tags                          = local.common_tags
}

resource "azurerm_container_app_environment" "main" {
  name                           = "${var.project_name}-cae"
  location                       = var.location
  resource_group_name            = var.resource_group_name
  log_analytics_workspace_id     = azurerm_log_analytics_workspace.main.id
  infrastructure_subnet_id       = var.container_apps_subnet_id
  internal_load_balancer_enabled = false
  tags                           = local.common_tags
}

resource "azurerm_container_app" "api" {
  name                         = "${var.project_name}-api"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = var.resource_group_name
  revision_mode                = "Single"
  tags                         = local.common_tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.api.id]
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = var.database_url_key_vault_secret_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  secret {
    name                = "redis-url"
    key_vault_secret_id = var.redis_url_key_vault_secret_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  secret {
    name                = "admin-password"
    key_vault_secret_id = var.admin_password_key_vault_secret_id
    identity            = azurerm_user_assigned_identity.api.id
  }

  ingress {
    external_enabled           = true
    allow_insecure_connections = false
    target_port                = 10000
    transport                  = "auto"

    traffic_weight {
      percentage      = 100
      latest_revision = true
    }
  }

  template {
    min_replicas = 1
    max_replicas = 4

    container {
      name   = "api"
      image  = var.container_image
      cpu    = 1.0
      memory = "2Gi"

      env {
        name  = "PORT"
        value = "10000"
      }
      env {
        name  = "ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "LLM_PROVIDER"
        value = "azure_foundry"
      }
      env {
        name  = "AZURE_FOUNDRY_ENDPOINT"
        value = var.azure_foundry_endpoint
      }
      env {
        name  = "AZURE_FOUNDRY_DEPLOYMENT"
        value = var.azure_foundry_deployment
      }
      env {
        name  = "AZURE_CLIENT_ID"
        value = azurerm_user_assigned_identity.api.client_id
      }
      env {
        name  = "SESSION_COOKIE_SECURE"
        value = "true"
      }
      env {
        name  = "TRUST_FORWARDED_FOR"
        value = "true"
      }
      env {
        name  = "TRUSTED_PROXIES"
        value = var.trusted_proxy_cidr
      }
      env {
        name  = "ALLOWED_ORIGINS"
        value = var.allowed_origins
      }
      env {
        name  = "JOB_EXECUTION_MODE"
        value = "redis"
      }
      env {
        name  = "LANGGRAPH_STRICT_MSGPACK"
        value = "true"
      }
      env {
        name  = "OTEL_ENABLED"
        value = "true"
      }
      env {
        name  = "OTEL_SERVICE_NAME"
        value = "${var.project_name}-api"
      }
      env {
        name  = "OTEL_EXPORTER_OTLP_ENDPOINT"
        value = var.otel_exporter_otlp_endpoint
      }
      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      env {
        name        = "REDIS_URL"
        secret_name = "redis-url"
      }
      env {
        name        = "ADMIN_PASSWORD"
        secret_name = "admin-password"
      }

      liveness_probe {
        transport = "HTTP"
        port      = 10000
        path      = "/healthz"
      }

      readiness_probe {
        transport = "HTTP"
        port      = 10000
        path      = "/readyz"
      }
    }
  }
}
