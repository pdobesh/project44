variable "region" {
  description = "AWS region; must match the bootstrap region."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "project44"
}

variable "instance_type" {
  description = "Must be one of the bootstrap's allowed_instance_types, or RunInstances is denied."
  type        = string
  default     = "m7i-flex.large"
}

variable "node_enabled" {
  # Off by default: every apply from main and the nightly reaper leave the node off.
  # Only session.yml start passes true.
  description = "Whether the node exists. Each start is a fresh node that converges from git."
  type        = bool
  default     = false
}

variable "node_instance_profile" {
  description = "Instance profile created by infra/bootstrap (GitHub variable NODE_INSTANCE_PROFILE)."
  type        = string
}

variable "subnet_id" {
  description = "Subnet from infra/bootstrap (GitHub variable NODE_SUBNET_ID)."
  type        = string
}

variable "security_group_id" {
  description = "Security group from infra/bootstrap (GitHub variable NODE_SECURITY_GROUP_ID)."
  type        = string
}

variable "root_volume_gb" {
  description = "Root volume size; the free tier covers 30 GB of gp3 in total, the apply role allows at most 30."
  type        = number
  default     = 30
}

variable "k3s_version" {
  description = "k3s release installed on the node."
  type        = string
  default     = "v1.37.3+k3s1"
}

variable "k3s_sha256" {
  description = "SHA256 of the k3s amd64 binary of k3s_version (from sha256sum-amd64.txt of the release)."
  type        = string
  default     = "08ff1663d3e1aa392785c3d8928a33b296ccb6753037e00b490ce35a9810ec3c"
}

variable "k3s_install_commit" {
  description = "k3s-io/k3s commit whose install.sh is used (the commit of k3s_version)."
  type        = string
  default     = "77c474604bef328a4fd421fd5161c9ab3acedf32"
}

variable "k3s_install_sha256" {
  description = "SHA256 of install.sh at k3s_install_commit."
  type        = string
  default     = "ed01f89fd977bf20ac1516bbebf8370bf3ddbaa55dac8aba610956a4c78cc00b"
}

variable "git_repository" {
  description = "GitHub repository (owner/name) the node installs Flux from; must match deploy/flux-system/gotk-sync.yaml."
  type        = string
  default     = "pdobesh/project44"
}

variable "git_branch" {
  description = "Branch Flux syncs after the first boot."
  type        = string
  default     = "main"
}

variable "git_commit" {
  # From github.sha of the workflow run (TF_VAR_git_commit), never from an input:
  # commits of forks are reachable through this repository's URLs too.
  description = "Commit whose deploy/flux-system the node installs Flux from on first boot."
  type        = string
  validation {
    condition     = can(regex("^[0-9a-f]{40}$", var.git_commit))
    error_message = "git_commit must be a full 40-character commit SHA."
  }
}
