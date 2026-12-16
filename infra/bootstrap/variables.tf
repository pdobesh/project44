variable "region" {
  # The account's organization allows only eu-north-1 (a service control policy
  # denies regional calls elsewhere; global services like IAM still work).
  description = "AWS region for the state bucket and all infrastructure."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "project44"
}

variable "github_owner" {
  description = "GitHub user or organization that owns the repository."
  type        = string
}

variable "github_repo" {
  description = "Repository name (without owner)."
  type        = string
  validation {
    # A terraform.tfvars copied from another project would make this project's CI roles
    # trust that project's repository.
    condition     = var.github_repo == var.project
    error_message = "github_repo must equal project (this repository is named after the project)."
  }
}

variable "github_owner_id" {
  description = "Numeric ID of the owner: gh api users/<owner> --jq .id"
  type        = number
}

variable "github_repo_id" {
  description = "Numeric ID of the repository: gh api repos/<owner>/<repo> --jq .id"
  type        = number
}

variable "github_environment" {
  description = "GitHub environment whose jobs may assume the apply role."
  type        = string
  default     = "infra"
}

variable "github_cleanup_environment" {
  description = "GitHub environment whose jobs may assume the cleanup role (nightly reaper)."
  type        = string
  default     = "cleanup"
}

variable "create_oidc_provider" {
  # projekt41 (Brief 1) owns the GitHub OIDC provider of this account.
  description = "Set to true only if the account has no GitHub OIDC provider yet."
  type        = bool
  default     = false
}

variable "manage_instance_metadata_defaults" {
  # The account default (IMDSv2, hop limit 1) is a regional singleton. project42's
  # bootstrap already manages it; two states owning it would undo each other on destroy.
  description = "Manage the account's EC2 instance metadata defaults in this region."
  type        = bool
  default     = false
}

variable "allowed_instance_types" {
  description = "Instance types the CI apply role may launch."
  type        = list(string)
  default     = ["m7i-flex.large"]
}

variable "budget_usd" {
  description = "Monthly cost budget in USD. Alerts at 50 % actual and 100 % forecast."
  type        = number
  default     = 5
}

variable "budget_email" {
  description = "Where budget alerts go. Keep it in a local, gitignored tfvars file."
  type        = string
}

variable "operator_principal_arn" {
  # Contains the account ID: keep it in the local, gitignored terraform.tfvars.
  description = "The owner's own IAM user, the only principal that may assume <project>-rl-operator."
  type        = string
  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:user/[A-Za-z0-9+=,.@_-]+$", var.operator_principal_arn))
    error_message = "operator_principal_arn must be an IAM user ARN (not :root, not a role)."
  }
}
