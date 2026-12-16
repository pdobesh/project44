output "state_bucket" {
  description = "GitHub secret TF_STATE_BUCKET (contains the account ID)"
  value       = aws_s3_bucket.state.bucket
}

output "region" {
  description = "GitHub variable AWS_REGION"
  value       = var.region
}

output "plan_role_arn" {
  description = "GitHub secret PLAN_ROLE_ARN (contains the account ID)"
  value       = aws_iam_role.plan.arn
}

output "apply_role_arn" {
  description = "GitHub secret APPLY_ROLE_ARN of the environment infra (contains the account ID)"
  value       = aws_iam_role.apply.arn
}

output "cleanup_role_arn" {
  description = "GitHub secret CLEANUP_ROLE_ARN of the environment cleanup (contains the account ID)"
  value       = aws_iam_role.cleanup.arn
}

output "node_instance_profile" {
  description = "GitHub variable NODE_INSTANCE_PROFILE"
  value       = aws_iam_instance_profile.node.name
}

output "node_subnet_id" {
  description = "GitHub variable NODE_SUBNET_ID"
  value       = aws_subnet.public.id
}

output "node_security_group_id" {
  description = "GitHub variable NODE_SECURITY_GROUP_ID"
  value       = aws_security_group.node.id
}

output "gh_commands" {
  description = "Run these to store the outputs in GitHub. Values with the account ID go to secrets, which the public logs mask."
  value       = <<-EOT
    gh secret set TF_STATE_BUCKET --body "${aws_s3_bucket.state.bucket}"
    gh secret set PLAN_ROLE_ARN --body "${aws_iam_role.plan.arn}"
    gh secret set APPLY_ROLE_ARN --env ${var.github_environment} --body "${aws_iam_role.apply.arn}"
    gh secret set CLEANUP_ROLE_ARN --env ${var.github_cleanup_environment} --body "${aws_iam_role.cleanup.arn}"
    gh variable set AWS_REGION --body "${var.region}"
    gh variable set NODE_INSTANCE_PROFILE --body "${aws_iam_instance_profile.node.name}"
    gh variable set NODE_SUBNET_ID --body "${aws_subnet.public.id}"
    gh variable set NODE_SECURITY_GROUP_ID --body "${aws_security_group.node.id}"
    gh variable set AWS_ENABLED --body "true"
  EOT
}

output "operator_role_arn" {
  description = "Role for drills and evidence from the laptop (contains the account ID: local only)"
  value       = aws_iam_role.operator.arn
}

output "operator_aws_config" {
  description = "Add to ~/.aws/config in WSL; source_profile is the profile of the user in operator_principal_arn."
  value       = <<-EOT
    [profile ${var.project}-rl-operator]
    role_arn = ${aws_iam_role.operator.arn}
    source_profile = <profile of the user in operator_principal_arn>
    region = ${var.region}
    duration_seconds = 3600
  EOT
}

output "ssm_documents" {
  description = "SSM documents the operator role may run"
  value       = [aws_ssm_document.drill.name, aws_ssm_document.evidence.name]
}
