output "cloud_run_uri" {
  value       = google_cloud_run_v2_service.api.uri
  description = "HTTPS Cloud Run v2 service URI."
}

output "cloud_sql_private_ip" {
  value       = google_sql_database_instance.postgres.private_ip_address
  description = "Private Cloud SQL PostgreSQL 16 IP address."
}

output "memorystore_redis_host" {
  value       = google_redis_instance.redis.host
  description = "Private Memorystore Redis 7 TLS host."
}

output "service_account_email" {
  value       = google_service_account.api.email
  description = "Least-privilege Cloud Run Service Account email (Workload Identity / ADC)."
}
