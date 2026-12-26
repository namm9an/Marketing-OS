resource "google_service_account" "api" {
  account_id   = "${var.project_name}-api-sa"
  display_name = "Assay API Cloud Run Service Account (Workload Identity / ADC)"
}

resource "google_project_iam_member" "vertex_ai_user" {
  project = var.gcp_project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_project_iam_member" "cloudsql_client" {
  project = var.gcp_project_id
  role    = "roles/cloudsql.client"
  member  = "serviceAccount:${google_service_account.api.email}"
}

resource "google_secret_manager_secret_iam_member" "secrets_access" {
  for_each = toset([
    var.database_url_secret_id,
    var.redis_url_secret_id,
    var.admin_password_secret_id,
  ])
  project   = var.gcp_project_id
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.api.email}"
}

resource "google_sql_database_instance" "postgres" {
  name                = "${var.project_name}-postgres"
  database_version    = "POSTGRES_16"
  region              = var.gcp_region
  deletion_protection = true

  settings {
    tier              = "db-custom-2-7680"
    availability_type = "REGIONAL"

    ip_configuration {
      ipv4_enabled    = false
      private_network = var.vpc_network_id
      ssl_mode        = "ENCRYPTED_ONLY"
    }

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
    }
  }
}

resource "google_sql_database" "assay" {
  name     = "assay"
  instance = google_sql_database_instance.postgres.name
}

resource "google_redis_instance" "redis" {
  name                    = "${var.project_name}-redis"
  tier                    = "STANDARD_HA"
  memory_size_gb          = 2
  region                  = var.gcp_region
  redis_version           = "REDIS_7_0"
  authorized_network      = var.vpc_network_id
  auth_enabled            = true
  transit_encryption_mode = "SERVER_AUTHENTICATION"
}

resource "google_cloud_run_v2_service" "api" {
  name     = "${var.project_name}-api"
  location = var.gcp_region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.api.email
    timeout         = "180s"

    scaling {
      min_instance_count = 1
      max_instance_count = 4
    }

    vpc_access {
      egress = "PRIVATE_RANGES_ONLY"
      network_interfaces {
        network    = var.vpc_network_id
        subnetwork = var.vpc_subnet_id
      }
    }

    containers {
      image = var.container_image

      ports {
        container_port = 10000
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
      }

      env {
        name  = "ENVIRONMENT"
        value = "production"
      }
      env {
        name  = "LLM_PROVIDER"
        value = "vertex_ai"
      }
      env {
        name  = "VERTEX_PROJECT_ID"
        value = var.gcp_project_id
      }
      env {
        name  = "VERTEX_LOCATION"
        value = var.gcp_region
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
        name = "DATABASE_URL"
        value_source {
          secret_key_ref {
            secret  = var.database_url_secret_id
            version = var.secret_version
          }
        }
      }
      env {
        name = "REDIS_URL"
        value_source {
          secret_key_ref {
            secret  = var.redis_url_secret_id
            version = var.secret_version
          }
        }
      }
      env {
        name = "ADMIN_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = var.admin_password_secret_id
            version = var.secret_version
          }
        }
      }

      startup_probe {
        http_get {
          path = "/readyz"
          port = 10000
        }
        initial_delay_seconds = 10
        period_seconds        = 10
        failure_threshold     = 6
      }

      liveness_probe {
        http_get {
          path = "/healthz"
          port = 10000
        }
        period_seconds    = 15
        failure_threshold = 3
      }
    }
  }
}
