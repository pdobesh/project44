# One-time bootstrap, applied locally by the owner with admin credentials.
# Creates what the CI pipeline needs before it can run Terraform itself:
#   - S3 bucket for remote state (native S3 locking, no DynamoDB)
#   - GitHub Actions OIDC identity provider
#   - three IAM roles: read-only "plan" (pull requests), "apply" (environment "infra")
#     and "cleanup" (environment "cleanup": the nightly reaper, terminate only)
#   - the k3s node's IAM role and instance profile (SSM only), so CI needs no IAM writes
#   - the node's network (network.tf), so CI needs no network writes
#   - the SSM documents for drills and evidence and the owner's operator role
#     (operator.tf), so CI needs no SSM writes
#   - a monthly cost budget with an e-mail alert
# Its own state stays local (gitignored). Losing it is not fatal: everything can be imported.

terraform {
  required_version = "~> 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform-bootstrap"
    }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  # The repository uses GitHub's immutable OIDC subject: owner and repository names
  # carry their numeric IDs, so a renamed or re-registered name cannot match.
  #   gh api repos/<owner>/<repo>/actions/oidc/customization/sub  -> sub_claim_prefix
  oidc_sub_prefix = "repo:${var.github_owner}@${var.github_owner_id}/${var.github_repo}@${var.github_repo_id}"
  oidc_host       = "token.actions.githubusercontent.com"
  oidc_arn = (var.create_oidc_provider
    ? aws_iam_openid_connect_provider.github[0].arn
  : "arn:${local.partition}:iam::${local.account_id}:oidc-provider/${local.oidc_host}")
  state_bucket = "${var.project}-tfstate-${local.account_id}"
  state_prefix = "infra/"
}

# ---------------------------------------------------------------- state bucket

resource "aws_s3_bucket" "state" {
  bucket = local.state_bucket
}

resource "aws_s3_bucket_ownership_controls" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "state" {
  bucket                  = aws_s3_bucket.state.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "state" {
  bucket = aws_s3_bucket.state.id
  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3 as for the backup bucket; a customer-managed KMS key is out of scope (PLAN.md section 14).
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "state" {
  bucket = aws_s3_bucket.state.id
  rule {
    id     = "expire-old-state-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 90
    }
  }
}

resource "aws_s3_bucket_policy" "state" {
  bucket = aws_s3_bucket.state.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "DenyInsecureTransport"
      Effect    = "Deny"
      Principal = "*"
      Action    = "s3:*"
      Resource  = [aws_s3_bucket.state.arn, "${aws_s3_bucket.state.arn}/*"]
      Condition = { Bool = { "aws:SecureTransport" = "false" } }
    }]
  })
  depends_on = [aws_s3_bucket_public_access_block.state]
}

# ---------------------------------------------------------------- GitHub OIDC

resource "aws_iam_openid_connect_provider" "github" {
  count          = var.create_oidc_provider ? 1 : 0
  url            = "https://${local.oidc_host}"
  client_id_list = ["sts.amazonaws.com"]
  # AWS trusts GitHub's OIDC endpoint via its own CA store; no thumbprint needed.
}

data "aws_iam_policy_document" "trust_plan" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    # Pull requests only (from branches of this repo; forks get no OIDC token).
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${local.oidc_sub_prefix}:pull_request"]
    }
  }
}

data "aws_iam_policy_document" "trust_apply" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    # Only jobs that run in the protected GitHub environment "infra".
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${local.oidc_sub_prefix}:environment:${var.github_environment}"]
    }
  }
}

data "aws_iam_policy_document" "trust_cleanup" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [local.oidc_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:aud"
      values   = ["sts.amazonaws.com"]
    }
    # Only jobs in the GitHub environment "cleanup" (branch main only, no reviewers:
    # the reaper runs unattended, so this role cannot create anything).
    condition {
      test     = "StringEquals"
      variable = "${local.oidc_host}:sub"
      values   = ["${local.oidc_sub_prefix}:environment:${var.github_cleanup_environment}"]
    }
  }
}

# ---------------------------------------------------------------- shared: state access

# Plan runs code from pull request branches, so it may read state and take the lock,
# but never write the state itself.
data "aws_iam_policy_document" "state_plan" {
  statement {
    sid       = "ListStateBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${local.state_prefix}*"]
    }
  }
  statement {
    sid       = "ReadState"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.state.arn}/${local.state_prefix}*"]
  }
  # Native S3 locking creates and deletes <key>.tflock next to the state.
  statement {
    sid       = "LockOnly"
    actions   = ["s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/${local.state_prefix}*.tflock"]
  }
}

data "aws_iam_policy_document" "state_apply" {
  statement {
    sid       = "ListStateBucket"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.state.arn]
    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = ["${local.state_prefix}*"]
    }
  }
  statement {
    sid       = "ReadWriteState"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.state.arn}/${local.state_prefix}*"]
  }
  # Only the lock file is ever deleted; the state object itself never is.
  statement {
    sid       = "DeleteLockOnly"
    actions   = ["s3:DeleteObject"]
    resources = ["${aws_s3_bucket.state.arn}/${local.state_prefix}*.tflock"]
  }
}

# ---------------------------------------------------------------- node role
# Created here, not by CI: the apply role then needs no IAM write access at all,
# so a compromised apply job cannot mint itself an admin role.

data "aws_iam_policy_document" "trust_ec2" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "node" {
  name               = "${var.project}-node"
  description        = "k3s node: SSM Session Manager only"
  assume_role_policy = data.aws_iam_policy_document.trust_ec2.json
}

# Session Manager only. Not AmazonSSMManagedInstanceCore: that one also reads every
# SSM parameter in the account, which a compromised node should not get.
data "aws_iam_policy_document" "node_ssm" {
  statement {
    sid = "SessionManagerAgent"
    actions = [
      "ssm:UpdateInstanceInformation",
      "ssm:ListAssociations",
      "ssm:ListInstanceAssociations",
      "ssmmessages:CreateControlChannel",
      "ssmmessages:CreateDataChannel",
      "ssmmessages:OpenControlChannel",
      "ssmmessages:OpenDataChannel",
      "ec2messages:AcknowledgeMessage",
      "ec2messages:DeleteMessage",
      "ec2messages:FailMessage",
      "ec2messages:GetEndpoint",
      "ec2messages:GetMessages",
      "ec2messages:SendReply",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "node_ssm" {
  name   = "session-manager"
  role   = aws_iam_role.node.id
  policy = data.aws_iam_policy_document.node_ssm.json
}

resource "aws_iam_instance_profile" "node" {
  name = "${var.project}-node"
  role = aws_iam_role.node.name
}

# ---------------------------------------------------------------- plan role

resource "aws_iam_role" "plan" {
  name                 = "${var.project}-gha-plan"
  description          = "GitHub Actions: terraform plan (read-only)"
  assume_role_policy   = data.aws_iam_policy_document.trust_plan.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "plan_read" {
  name   = "terraform-read"
  role   = aws_iam_role.plan.id
  policy = data.aws_iam_policy_document.terraform_read.json
}

resource "aws_iam_role_policy" "plan_state" {
  name   = "terraform-state"
  role   = aws_iam_role.plan.id
  policy = data.aws_iam_policy_document.state_plan.json
}

# ---------------------------------------------------------------- apply role
# CI manages only the node: the network is created here, by the owner. The apply role
# can launch an instance of an allowed type, from an Amazon AMI, into the project's
# subnet and security group, and can change or terminate only instances it tagged.

locals {
  ec2_arn = "arn:${local.partition}:ec2:${var.region}:${local.account_id}"
}

data "aws_iam_policy_document" "apply" {
  # The new instance: allowed type, tagged Project=<project> in the same request.
  statement {
    sid       = "RunInstanceAllowedTypeTagged"
    actions   = ["ec2:RunInstances"]
    resources = ["${local.ec2_arn}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:InstanceType"
      values   = var.allowed_instance_types
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/Project"
      values   = [var.project]
    }
    # Shared hardware only (dedicated tenancy costs extra) and IMDSv2 only.
    condition {
      test     = "StringEquals"
      variable = "ec2:Tenancy"
      values   = ["default"]
    }
    condition {
      test     = "StringEquals"
      variable = "ec2:MetadataHttpTokens"
      values   = ["required"]
    }
    # Hop limit 1: pods cannot reach the node's credentials.
    condition {
      test     = "NumericLessThanEquals"
      variable = "ec2:MetadataHttpPutResponseHopLimit"
      values   = ["1"]
    }
  }

  # The root volume: encrypted gp3, at most the free-tier 30 GB.
  statement {
    sid       = "RunInstanceVolume"
    actions   = ["ec2:RunInstances"]
    resources = ["${local.ec2_arn}:volume/*"]
    condition {
      test     = "Bool"
      variable = "ec2:Encrypted"
      values   = ["true"]
    }
    condition {
      test     = "StringEquals"
      variable = "ec2:VolumeType"
      values   = ["gp3"]
    }
    condition {
      test     = "NumericLessThanEquals"
      variable = "ec2:VolumeSize"
      values   = ["30"]
    }
  }

  # The network interface: only in the project subnet.
  statement {
    sid       = "RunInstanceEni"
    actions   = ["ec2:RunInstances"]
    resources = ["${local.ec2_arn}:network-interface/*"]
    condition {
      test     = "ArnEquals"
      variable = "ec2:Subnet"
      values   = [aws_subnet.public.arn]
    }
  }

  # Only into the project's subnet and security group.
  statement {
    sid     = "RunInstanceInProjectNetwork"
    actions = ["ec2:RunInstances"]
    resources = [
      aws_subnet.public.arn,
      aws_security_group.node.arn,
    ]
  }

  # Only AMIs owned by Amazon (no community or marketplace images).
  statement {
    sid       = "RunInstanceAmazonAmi"
    actions   = ["ec2:RunInstances"]
    resources = ["arn:${local.partition}:ec2:${var.region}::image/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:Owner"
      values   = ["amazon"]
    }
  }

  # Tags only as part of RunInstances (tag on create); never on existing resources,
  # so the role cannot adopt a foreign instance by tagging it.
  statement {
    sid       = "TagOnLaunchOnly"
    actions   = ["ec2:CreateTags"]
    resources = ["${local.ec2_arn}:instance/*", "${local.ec2_arn}:volume/*", "${local.ec2_arn}:network-interface/*"]
    condition {
      test     = "StringEquals"
      variable = "ec2:CreateAction"
      values   = ["RunInstances"]
    }
  }

  # Changing and terminating: only instances tagged Project=<project>.
  statement {
    sid = "ManageProjectInstances"
    actions = [
      "ec2:TerminateInstances", "ec2:StartInstances", "ec2:StopInstances",
      "ec2:AssociateIamInstanceProfile", "ec2:ReplaceIamInstanceProfileAssociation",
      "ec2:DisassociateIamInstanceProfile",
      "ec2:CreateTags", "ec2:DeleteTags",
    ]
    resources = ["${local.ec2_arn}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project]
    }
  }

  # The node is replaced, never modified in place (count on/off, user_data replaces).
  # No attribute change at all: not the type, the security groups or the user data.
  statement {
    sid       = "DenyModifyInstanceAttribute"
    effect    = "Deny"
    actions   = ["ec2:ModifyInstanceAttribute"]
    resources = ["*"]
  }

  # The project tag on an instance cannot be removed or changed.
  statement {
    sid       = "DenyProjectTagChange"
    effect    = "Deny"
    actions   = ["ec2:DeleteTags", "ec2:CreateTags"]
    resources = ["*"]
    condition {
      test     = "ForAnyValue:StringEquals"
      variable = "aws:TagKeys"
      values   = ["Project"]
    }
    condition {
      test     = "StringNotEquals"
      variable = "ec2:CreateAction"
      values   = ["RunInstances"]
    }
  }

  # DeleteTags without a key list removes every tag, Project included.
  statement {
    sid       = "DenyDeleteAllTags"
    effect    = "Deny"
    actions   = ["ec2:DeleteTags"]
    resources = ["*"]
    condition {
      test     = "Null"
      variable = "aws:TagKeys"
      values   = ["true"]
    }
  }

  # The only IAM permission: hand the pre-made node role to EC2.
  statement {
    sid       = "PassNodeRoleToEc2"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.node.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "apply" {
  name                 = "${var.project}-gha-apply"
  description          = "GitHub Actions: terraform apply (environment ${var.github_environment})"
  assume_role_policy   = data.aws_iam_policy_document.trust_apply.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "apply_read" {
  name   = "terraform-read"
  role   = aws_iam_role.apply.id
  policy = data.aws_iam_policy_document.terraform_read.json
}

resource "aws_iam_role_policy" "apply_state" {
  name   = "terraform-state"
  role   = aws_iam_role.apply.id
  policy = data.aws_iam_policy_document.state_apply.json
}

resource "aws_iam_role_policy" "apply_infra" {
  name   = "infra-write"
  role   = aws_iam_role.apply.id
  policy = data.aws_iam_policy_document.apply.json
}

# ---------------------------------------------------------------- cleanup role
# The nightly reaper runs `terraform apply -var=node_enabled=false` without a human
# approval. Its role reads like the plan role, writes the state, and can only terminate
# instances tagged Project=<project>. Explicit denies keep it from creating, starting or
# changing anything, so a reaper run with a wrong variable fails instead of launching.

data "aws_iam_policy_document" "cleanup" {
  statement {
    sid       = "TerminateProjectInstances"
    actions   = ["ec2:TerminateInstances"]
    resources = ["${local.ec2_arn}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project]
    }
  }
  statement {
    sid    = "DenyCreateStartChange"
    effect = "Deny"
    actions = [
      "ec2:RunInstances", "ec2:StartInstances",
      "ec2:Create*", "ec2:Modify*", "ec2:Associate*", "ec2:Replace*",
      "ec2:Attach*", "ec2:Import*", "ec2:Copy*", "ec2:Authorize*",
      "iam:PassRole", "iam:Create*", "iam:Put*", "iam:Attach*", "iam:Update*",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role" "cleanup" {
  name                 = "${var.project}-gha-cleanup"
  description          = "GitHub Actions: nightly reaper (environment ${var.github_cleanup_environment}), terminate only"
  assume_role_policy   = data.aws_iam_policy_document.trust_cleanup.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "cleanup_read" {
  name   = "terraform-read"
  role   = aws_iam_role.cleanup.id
  policy = data.aws_iam_policy_document.terraform_read.json
}

resource "aws_iam_role_policy" "cleanup_state" {
  name   = "terraform-state"
  role   = aws_iam_role.cleanup.id
  policy = data.aws_iam_policy_document.state_apply.json
}

resource "aws_iam_role_policy" "cleanup_terminate" {
  name   = "terminate-only"
  role   = aws_iam_role.cleanup.id
  policy = data.aws_iam_policy_document.cleanup.json
}

# ---------------------------------------------------------------- read access
# Only the reads infra/ needs, not ReadOnlyAccess: plan runs code from pull request
# branches and its output is public, so it must not be able to read data in the
# account (S3 objects, parameters, function settings, logs ...).

data "aws_iam_policy_document" "terraform_read" {
  statement {
    sid = "Ec2Read"
    actions = [
      # Enumerated, not ec2:Describe*: that includes DescribeInstanceAttribute (user
      # data) and DescribeLaunchTemplateVersions of every workload in the account.
      "ec2:DescribeInstances",
      "ec2:DescribeInstanceStatus",
      "ec2:DescribeInstanceTypes",
      "ec2:DescribeInstanceTypeOfferings",
      "ec2:DescribeInstanceCreditSpecifications",
      "ec2:DescribeIamInstanceProfileAssociations",
      "ec2:DescribeImages",
      "ec2:DescribeVolumes",
      "ec2:DescribeVolumesModifications",
      "ec2:DescribeTags",
      "ec2:DescribeNetworkInterfaces",
      "ec2:DescribeSubnets",
      "ec2:DescribeSecurityGroups",
      "ec2:DescribeSecurityGroupRules",
      "ec2:DescribeVpcs",
      "ec2:DescribeVpcAttribute",
      "ec2:DescribeAvailabilityZones",
      "ec2:DescribeAccountAttributes",
      "ec2:DescribeRegions",
      "ec2:GetInstanceMetadataDefaults",
      "ec2:GetDefaultCreditSpecification",
      "ec2:GetEbsEncryptionByDefault",
      "ec2:GetEbsDefaultKmsKeyId",
    ]
    resources = ["*"]
  }
  # Instance attributes (including user data) only of the project's node.
  statement {
    sid       = "NodeInstanceAttributes"
    actions   = ["ec2:DescribeInstanceAttribute"]
    resources = ["${local.ec2_arn}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/Project"
      values   = [var.project]
    }
  }
  statement {
    sid       = "PublicAmiParameter"
    actions   = ["ssm:GetParameter", "ssm:GetParameters"]
    resources = ["arn:${local.partition}:ssm:${var.region}::parameter/aws/service/ami-amazon-linux-latest/*"]
  }
  statement {
    sid       = "NodeInstanceProfile"
    actions   = ["iam:GetInstanceProfile", "iam:GetRole"]
    resources = [aws_iam_instance_profile.node.arn, aws_iam_role.node.arn]
  }
  statement {
    sid       = "Identity"
    actions   = ["sts:GetCallerIdentity"]
    resources = ["*"]
  }
}

# ---------------------------------------------------------------- cost guard

resource "aws_budgets_budget" "monthly" {
  name         = "${var.project}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
