# ---------------------------------------------------------------- backup bucket (Brief 4)
# PostgreSQL dumps written by the node every 5 minutes (PLAN.md D3-D8). Created here, by
# the owner: no CI role can change the bucket, its policy, its lifecycle or the node's
# access to it, because the CI roles have no IAM and no S3 bucket rights at all.
#
# The policies are built with jsonencode from names, not from resource attributes, so
# they are known at plan time: tests/backup.tftest.hcl checks them without AWS.

variable "backup_extra_admin_arns" {
  # Contains the account ID: set it only in the local, gitignored terraform.tfvars.
  description = "IAM users or roles besides operator_principal_arn that may read, overwrite or delete backups and change the bucket's protection. Whoever applies this bootstrap must be one of them, or later applies cannot update the bucket policy."
  type        = list(string)
  default     = []
  validation {
    condition = alltrue([
      for a in var.backup_extra_admin_arns :
      can(regex("^arn:aws:iam::[0-9]{12}:(user|role)/[A-Za-z0-9+=,.@_/-]+$", a))
      && !can(regex(":role/[^/]*-(node|gha-[a-z]+|rl-operator)$", a))
    ])
    error_message = "Each entry must be an IAM user or role ARN (not :root, not an assumed-role session, not the node, CI or operator role)."
  }
}

locals {
  # Contains the account ID: never committed, the node derives the same name (D12).
  backup_bucket     = "${var.project}-backup-${local.account_id}"
  backup_bucket_arn = "arn:${local.partition}:s3:::${local.backup_bucket}"
  backup_prefix     = "postgres/"
  node_role_arn     = "arn:${local.partition}:iam::${local.account_id}:role/${var.project}-node"
  # The only principals that may still read dumps, overwrite or delete backups, or change
  # the bucket's protection. Explicit, not "whoever runs Terraform": a plan by claude-ro
  # must not move the exception. Whoever applies this bootstrap must be in the list.
  backup_admin_arns = distinct(concat([var.operator_principal_arn], var.backup_extra_admin_arns))
}

resource "aws_s3_bucket" "backup" {
  bucket = local.backup_bucket
  # The backups must outlive every node, session and reaper run.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_ownership_controls" "backup" {
  bucket = aws_s3_bucket.backup.id
  rule {
    object_ownership = "BucketOwnerEnforced" # ACLs off
  }
}

resource "aws_s3_bucket_public_access_block" "backup" {
  bucket                  = aws_s3_bucket.backup.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backup" {
  bucket = aws_s3_bucket.backup.id
  versioning_configuration {
    status = "Enabled"
  }
}

# The brief asks for SSE-S3; a customer-managed KMS key is out of scope (PLAN.md section 14).
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "backup" {
  bucket = aws_s3_bucket.backup.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3, as the brief asks
    }
  }
}

# In a versioned bucket, expiring the current version only adds a delete marker: the data
# becomes a noncurrent version, which needs its own rule, and a delete marker left alone
# needs the second rule (S3 refuses days and expired_object_delete_marker in one rule).
resource "aws_s3_bucket_lifecycle_configuration" "backup" {
  bucket = aws_s3_bucket.backup.id
  rule {
    id     = "expire-after-7-days"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  rule {
    id     = "remove-expired-delete-markers"
    status = "Enabled"
    filter {}
    expiration {
      expired_object_delete_marker = true
    }
  }
  depends_on = [aws_s3_bucket_versioning.backup]
}

resource "aws_s3_bucket_policy" "backup" {
  bucket = aws_s3_bucket.backup.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource  = [local.backup_bucket_arn, "${local.backup_bucket_arn}/*"]
        Condition = { Bool = { "aws:SecureTransport" = "false" } }
      },
      {
        # Create only: an overwrite would turn the old dump into a noncurrent version,
        # which the lifecycle deletes after a day, so it would work like a delete. The
        # node uploads with If-None-Match: *; nobody but the owner writes without it.
        Sid       = "NobodyOverwrites"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:PutObject"
        Resource  = "${local.backup_bucket_arn}/*"
        Condition = {
          ArnNotEquals = { "aws:PrincipalArn" = local.backup_admin_arns }
          Null         = { "s3:if-none-match" = "true" }
        }
      },
      {
        # Dumps hold application data: only the node (backup, restore) and the owner read
        # them, whatever S3 read rights another principal of the account may have.
        Sid       = "OnlyNodeAndOwnerReadDumps"
        Effect    = "Deny"
        Principal = "*"
        Action    = ["s3:GetObject", "s3:GetObjectVersion"]
        Resource  = "${local.backup_bucket_arn}/*"
        Condition = { ArnNotEquals = { "aws:PrincipalArn" = concat([local.node_role_arn], local.backup_admin_arns) } }
      },
      {
        # Holds even if some role gets broader rights later. Lifecycle expiration is not
        # affected by bucket policies. Should every admin principal be gone, the account
        # root can always remove this policy (S3 keeps that right).
        Sid       = "OnlyTheOwnerDeletesOrUnprotects"
        Effect    = "Deny"
        Principal = "*"
        Action = [
          "s3:DeleteObject",
          "s3:DeleteObjectVersion",
          "s3:DeleteBucket",
          "s3:PutBucketPolicy",
          "s3:DeleteBucketPolicy",
          "s3:PutLifecycleConfiguration",
          "s3:PutBucketVersioning",
          "s3:PutEncryptionConfiguration",
          "s3:PutBucketPublicAccessBlock",
          "s3:PutBucketOwnershipControls",
          "s3:PutReplicationConfiguration",      # would copy every dump to another bucket
          "s3:PutInventoryConfiguration",        # would list every key into another bucket
          "s3:PutBucketObjectLockConfiguration", # retention could outlive the account
          "s3:PutBucketLogging",                 # would send key names and callers elsewhere
          "s3:PutBucketNotification",            # the same
        ]
        Resource  = [local.backup_bucket_arn, "${local.backup_bucket_arn}/*"]
        Condition = { ArnNotEquals = { "aws:PrincipalArn" = local.backup_admin_arns } }
      },
    ]
  })
  depends_on = [aws_s3_bucket_public_access_block.backup]
}

# ---------------------------------------------------------------- node access
# The brief: put, get and list on the backup prefix only. Nothing on the state bucket.

resource "aws_iam_role_policy" "node_backup" {
  name = "backup-objects"
  role = aws_iam_role.node.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # rl-backup.sh uploads the dump and its .sha256; restore.sh downloads them.
        Sid      = "WriteAndReadBackupObjects"
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:GetObject"]
        Resource = "${local.backup_bucket_arn}/${local.backup_prefix}*"
      },
      {
        # restore.sh and the evidence profile "backup" list the newest dumps.
        Sid       = "ListBackupPrefix"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.backup_bucket_arn
        Condition = { StringLike = { "s3:prefix" = "${local.backup_prefix}*" } }
      },
      {
        # A compromised node must not erase its own backups.
        Sid      = "NeverDelete"
        Effect   = "Deny"
        Action   = ["s3:DeleteObject", "s3:DeleteObjectVersion", "s3:DeleteBucket"]
        Resource = [local.backup_bucket_arn, "${local.backup_bucket_arn}/*"]
      },
    ]
  })
}

# ---------------------------------------------------------------- weekly audit (Phase 8)
# Read-only role for .github/workflows/backup-audit.yml: only that workflow file, only on
# main. It reads the bucket's settings and lists keys; it never reads a dump.

resource "aws_iam_role" "audit" {
  name                 = "${var.project}-gha-audit"
  description          = "GitHub Actions: read the backup bucket settings (backup-audit.yml on main)"
  max_session_duration = 3600
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Federated = local.oidc_arn }
      Action    = "sts:AssumeRoleWithWebIdentity"
      Condition = {
        StringEquals = {
          "${local.oidc_host}:aud"              = "sts.amazonaws.com"
          "${local.oidc_host}:sub"              = "${local.oidc_sub_prefix}:ref:refs/heads/main"
          "${local.oidc_host}:job_workflow_ref" = "${var.github_owner}/${var.github_repo}/.github/workflows/backup-audit.yml@refs/heads/main"
        }
      }
    }]
  })
}

resource "aws_iam_role_policy" "audit" {
  name = "backup-bucket-read"
  role = aws_iam_role.audit.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "ReadBucketSettings"
        Effect = "Allow"
        Action = [
          "s3:GetBucketVersioning",
          "s3:GetEncryptionConfiguration",
          "s3:GetBucketPublicAccessBlock",
          "s3:GetBucketOwnershipControls",
          "s3:GetBucketPolicy",
          "s3:GetLifecycleConfiguration",
        ]
        Resource = local.backup_bucket_arn
      },
      {
        Sid       = "ListBackupKeys"
        Effect    = "Allow"
        Action    = "s3:ListBucket"
        Resource  = local.backup_bucket_arn
        Condition = { StringLike = { "s3:prefix" = "${local.backup_prefix}*" } }
      },
    ]
  })
}

output "backup_bucket" {
  description = "GitHub secret BACKUP_BUCKET (contains the account ID)"
  value       = aws_s3_bucket.backup.bucket
}

output "audit_role_arn" {
  description = "GitHub secret AUDIT_ROLE_ARN (contains the account ID)"
  value       = aws_iam_role.audit.arn
}

output "gh_commands_backup" {
  description = "Run these once to store the backup outputs in GitHub secrets."
  value       = <<-EOT
    gh secret set BACKUP_BUCKET --body "${aws_s3_bucket.backup.bucket}"
    gh secret set AUDIT_ROLE_ARN --body "${aws_iam_role.audit.arn}"
  EOT
}
