# Checks the backup bucket, its policy and the node's access without AWS:
#   terraform init -backend=false && terraform test
# 123456789012 is the example account ID from the AWS documentation, not a real account.

mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
      arn        = "arn:aws:iam::123456789012:user/bootstrap-admin"
    }
  }
  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }
  mock_data "aws_availability_zones" {
    defaults = {
      names = ["eu-north-1a", "eu-north-1b", "eu-north-1c"]
    }
  }
  # The other roles' policies (main.tf, operator.tf) are not under test here, but the
  # provider validates them as JSON: a mocked random string would fail.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json          = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
      minified_json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

# region is pinned, see operator.tftest.hcl.
variables {
  region                  = "eu-north-1"
  github_owner            = "example-owner"
  github_repo             = "project44"
  github_owner_id         = 1001
  github_repo_id          = 2002
  budget_email            = "budget@example.com"
  operator_principal_arn  = "arn:aws:iam::123456789012:user/owner"
  backup_extra_admin_arns = ["arn:aws:iam::123456789012:user/bootstrap-admin"]
}

run "bucket_settings" {
  command = plan

  assert {
    condition     = aws_s3_bucket.backup.bucket == "project44-backup-123456789012"
    error_message = "Bucket name must be <project>-backup-<account id>."
  }
  assert {
    condition     = one(aws_s3_bucket_versioning.backup.versioning_configuration).status == "Enabled"
    error_message = "Versioning must be enabled."
  }
  assert {
    condition = length(aws_s3_bucket_server_side_encryption_configuration.backup.rule) == 1 && alltrue([
      for r in aws_s3_bucket_server_side_encryption_configuration.backup.rule :
      one(r.apply_server_side_encryption_by_default).sse_algorithm == "AES256"
    ])
    error_message = "Encryption must be SSE-S3 (AES256)."
  }
  assert {
    condition = alltrue([
      aws_s3_bucket_public_access_block.backup.block_public_acls,
      aws_s3_bucket_public_access_block.backup.block_public_policy,
      aws_s3_bucket_public_access_block.backup.ignore_public_acls,
      aws_s3_bucket_public_access_block.backup.restrict_public_buckets,
    ])
    error_message = "All four public access block flags must be true."
  }
  assert {
    condition     = one(aws_s3_bucket_ownership_controls.backup.rule).object_ownership == "BucketOwnerEnforced"
    error_message = "ACLs must be disabled (BucketOwnerEnforced)."
  }
}

run "lifecycle" {
  command = plan

  assert {
    condition = one([
      for r in aws_s3_bucket_lifecycle_configuration.backup.rule :
      one(r.expiration).days if r.id == "expire-after-7-days"
    ]) == 7
    error_message = "Current versions must expire after 7 days."
  }
  assert {
    condition = one([
      for r in aws_s3_bucket_lifecycle_configuration.backup.rule :
      one(r.noncurrent_version_expiration).noncurrent_days if r.id == "expire-after-7-days"
    ]) == 1
    error_message = "Noncurrent versions must expire after 1 day."
  }
  assert {
    condition = one([
      for r in aws_s3_bucket_lifecycle_configuration.backup.rule :
      one(r.abort_incomplete_multipart_upload).days_after_initiation if r.id == "expire-after-7-days"
    ]) == 1
    error_message = "Incomplete multipart uploads must be aborted after 1 day."
  }
  assert {
    condition = one([
      for r in aws_s3_bucket_lifecycle_configuration.backup.rule :
      one(r.expiration).expired_object_delete_marker if r.id == "remove-expired-delete-markers"
    ]) == true
    error_message = "Expired delete markers must be removed."
  }
}

run "bucket_policy" {
  command = plan

  assert {
    condition = one([
      for s in jsondecode(aws_s3_bucket_policy.backup.policy).Statement :
      try(s.Condition.Bool["aws:SecureTransport"], "") if s.Sid == "DenyInsecureTransport" && s.Effect == "Deny"
    ]) == "false"
    error_message = "The bucket policy must deny requests without TLS."
  }
  assert {
    condition = one([
      for s in jsondecode(aws_s3_bucket_policy.backup.policy).Statement :
      s.Effect == "Deny" && s.Action == "s3:PutObject"
      && try(s.Condition.Null["s3:if-none-match"], "") == "true"
      && toset(try(s.Condition.ArnNotEquals["aws:PrincipalArn"], [])) == toset(["arn:aws:iam::123456789012:user/owner", "arn:aws:iam::123456789012:user/bootstrap-admin"])
      if s.Sid == "NobodyOverwrites"
    ])
    error_message = "Everyone but the owner must be denied PutObject without If-None-Match (no overwrites)."
  }
  assert {
    condition = one([
      for s in jsondecode(aws_s3_bucket_policy.backup.policy).Statement :
      s.Effect == "Deny"
      && length(setsubtract(["s3:GetObject", "s3:GetObjectVersion"], flatten([s.Action]))) == 0
      && toset(try(s.Condition.ArnNotEquals["aws:PrincipalArn"], [])) == toset(["arn:aws:iam::123456789012:role/project44-node", "arn:aws:iam::123456789012:user/owner", "arn:aws:iam::123456789012:user/bootstrap-admin"])
      if s.Sid == "OnlyNodeAndOwnerReadDumps"
    ])
    error_message = "Only the node and the owner may read dumps."
  }
  assert {
    condition = one([
      for s in jsondecode(aws_s3_bucket_policy.backup.policy).Statement :
      s.Effect == "Deny"
      && length(setsubtract(["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:PutBucketPolicy", "s3:DeleteBucketPolicy", "s3:PutLifecycleConfiguration", "s3:PutBucketVersioning", "s3:PutReplicationConfiguration", "s3:PutInventoryConfiguration", "s3:PutBucketObjectLockConfiguration", "s3:PutBucketLogging", "s3:PutBucketNotification"], s.Action)) == 0
      && toset(try(s.Condition.ArnNotEquals["aws:PrincipalArn"], [])) == toset(["arn:aws:iam::123456789012:user/owner", "arn:aws:iam::123456789012:user/bootstrap-admin"])
      if s.Sid == "OnlyTheOwnerDeletesOrUnprotects"
    ])
    error_message = "Deletes and protection changes must be denied to everyone but the owner and the bootstrap admin."
  }
}

run "node_access" {
  command = plan

  assert {
    condition = alltrue([
      for s in jsondecode(aws_iam_role_policy.node_backup.policy).Statement :
      s.Effect == "Deny" || length([for a in flatten([s.Action]) : a if strcontains(a, "Delete")]) == 0
    ])
    error_message = "The node may not be allowed any delete action."
  }
  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.node_backup.policy).Statement :
      s.Resource if s.Sid == "WriteAndReadBackupObjects"
    ]) == "arn:aws:s3:::project44-backup-123456789012/postgres/*"
    error_message = "Object access must be limited to the postgres/ prefix of the backup bucket."
  }
  assert {
    condition = one([
      for s in jsondecode(aws_iam_role_policy.node_backup.policy).Statement :
      try(s.Condition.StringLike["s3:prefix"], "") if s.Sid == "ListBackupPrefix"
    ]) == "postgres/*"
    error_message = "Listing must be limited to the postgres/ prefix."
  }
  assert {
    condition = contains(flatten([
      for s in jsondecode(aws_iam_role_policy.node_backup.policy).Statement :
      flatten([s.Action]) if s.Effect == "Deny"
    ]), "s3:DeleteObject")
    error_message = "The node policy must deny deletes explicitly."
  }
  assert {
    condition     = !strcontains(aws_iam_role_policy.node_backup.policy, "tfstate")
    error_message = "The node must have no access to the state bucket."
  }
}

run "audit_role" {
  command = plan

  assert {
    condition     = one(jsondecode(aws_iam_role.audit.assume_role_policy).Statement).Condition.StringEquals["token.actions.githubusercontent.com:sub"] == "repo:example-owner@1001/project44@2002:ref:refs/heads/main"
    error_message = "The audit role must trust only the main branch of this repository."
  }
  assert {
    condition = endswith(
      one(jsondecode(aws_iam_role.audit.assume_role_policy).Statement).Condition.StringEquals["token.actions.githubusercontent.com:job_workflow_ref"],
      "/.github/workflows/backup-audit.yml@refs/heads/main"
    )
    error_message = "The audit role must trust only backup-audit.yml."
  }
  assert {
    condition = alltrue([
      for a in flatten([for s in jsondecode(aws_iam_role_policy.audit.policy).Statement : flatten([s.Action])]) :
      startswith(a, "s3:Get") && !startswith(a, "s3:GetObject") || a == "s3:ListBucket"
    ])
    error_message = "The audit role may only read bucket settings and list keys, never objects."
  }
}

# The admin exception must never go to a role that CI, the node or the operator assumes.
run "admin_list_rejects_ci_node_operator_roles" {
  command = plan
  variables {
    backup_extra_admin_arns = [
      "arn:aws:iam::123456789012:role/project44-gha-apply",
      "arn:aws:iam::123456789012:role/project44-node",
      "arn:aws:iam::123456789012:role/project44-rl-operator",
    ]
  }
  expect_failures = [var.backup_extra_admin_arns]
}
