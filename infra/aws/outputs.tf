output "ecs_cluster_name" {
  value = aws_ecs_cluster.main.name
}

output "gateway_service_name" {
  value = aws_ecs_service.gateway.name
}

output "rds_endpoint" {
  value = aws_db_instance.postgres.address
}

output "agent_task_role_arn" {
  value = aws_iam_role.agent_task.arn
}
