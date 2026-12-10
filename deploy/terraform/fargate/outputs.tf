output "cluster_arn" {
  value = aws_ecs_cluster.this.arn
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "service_name" {
  value = aws_ecs_service.ui.name
}

output "task_definition_arn" {
  value = aws_ecs_task_definition.this.arn
}

output "task_role_arns" {
  value       = [aws_iam_role.execution.arn, aws_iam_role.task.arn]
  description = "Hand these to the github_oidc root so CI may pass them when it runs tasks"
}

output "log_group" {
  value = aws_cloudwatch_log_group.this.name
}

output "run_once" {
  value       = "aws ecs run-task --cluster ${aws_ecs_cluster.this.name} --launch-type FARGATE --task-definition ${aws_ecs_task_definition.this.family} --network-configuration 'awsvpcConfiguration={subnets=[${join(",", data.aws_subnets.default.ids)}],securityGroups=[${aws_security_group.task.id}],assignPublicIp=ENABLED}' --overrides '{\"containerOverrides\":[{\"name\":\"ffagent\",\"command\":[\"run\",\"lineup\",\"--dry-run\"]}]}' --region ${var.region}"
  description = "Run one workflow now and read it in CloudWatch Logs"
}
