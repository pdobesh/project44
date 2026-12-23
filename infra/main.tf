# One k3s node, launched into the subnet and security group that infra/bootstrap
# created (network.tf there). CI manages only this instance.
#
# Nothing listens to the internet: the security group has no ingress rules.
# Flux pulls from GitHub and the node pulls images from GHCR (outbound only).
# Admin access is AWS SSM Session Manager (instance role from infra/bootstrap),
# so there is no SSH key, no port 22 and no public Kubernetes API.

# Amazon Linux 2023, latest at the time the instance is (re)created.
data "aws_ssm_parameter" "al2023" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
}

# ---------------------------------------------------------------- node

resource "aws_instance" "node" {
  count                  = var.node_enabled ? 1 : 0
  ami                    = data.aws_ssm_parameter.al2023.value
  instance_type          = var.instance_type
  subnet_id              = var.subnet_id
  vpc_security_group_ids = [var.security_group_id]
  iam_instance_profile   = var.node_instance_profile

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    k3s_version        = var.k3s_version
    k3s_sha256         = var.k3s_sha256
    k3s_install_commit = var.k3s_install_commit
    k3s_install_sha256 = var.k3s_install_sha256
    git_repository     = var.git_repository
    git_branch         = var.git_branch
    git_commit         = var.git_commit
  })
  # A changed bootstrap script (or a session start at a newer commit) means a new node:
  # every start is also the fresh-node test.
  user_data_replace_on_change = true

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # IMDSv2 only
    # Hop limit 1: containers (one network hop further) cannot reach the instance
    # metadata service, so a compromised pod cannot take the node's AWS credentials.
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    volume_type           = "gp3"
    volume_size           = var.root_volume_gb
    encrypted             = true
    delete_on_termination = true
  }

  tags = {
    Name = "${var.project}-node"
    # The triage agent of project47 may read this node: its live tool sends the read-only SSM
    # document rl-evidence to nodes with this tag only.
    RlLiveTarget = "true"
  }

  lifecycle {
    # A newer AMI alone should not replace a running node; replacements pick it up.
    ignore_changes = [ami]
  }
}
