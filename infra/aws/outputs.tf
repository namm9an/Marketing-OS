output "alb_dns_name" {
  value       = aws_lb.api.dns_name
  description = "HTTPS Application Load Balancer DNS name."
}

output "rds_endpoint" {
  value       = aws_db_instance.postgres.address
  description = "Private RDS PostgreSQL 16 endpoint."
}

output "redis_primary_endpoint" {
  value       = aws_elasticache_replication_group.redis.primary_endpoint_address
  description = "Private ElastiCache Redis 7 TLS endpoint."
}

output "ecs_task_role_arn" {
  value       = aws_iam_role.ecs_task.arn
  description = "Least-privilege ECS Task Role ARN for Bedrock IAM/IRSA."
}
