output "node_enabled" {
  value = var.node_enabled
}

output "instance_id" {
  description = "Empty when the node is off."
  value       = try(aws_instance.node[0].id, "")
}

output "public_ip" {
  description = "Outbound address of the node. Nothing listens on it."
  value       = try(aws_instance.node[0].public_ip, "")
  sensitive   = true # kept out of the public apply log
}

output "ssm_session" {
  description = "Shell on the node (needs the AWS CLI and the Session Manager plugin)."
  value       = var.node_enabled ? "aws ssm start-session --region ${var.region} --target ${aws_instance.node[0].id}" : ""
}
