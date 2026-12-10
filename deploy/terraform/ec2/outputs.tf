output "instance_id" {
  value = aws_instance.this.id
}

output "connect" {
  value       = "aws ssm start-session --target ${aws_instance.this.id} --region ${var.region}"
  description = "Open a shell on the host (no SSH, no keys); then run `ffagent run lineup`"
}
