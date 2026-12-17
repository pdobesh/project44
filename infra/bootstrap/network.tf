# The node's network, created by the owner with the bootstrap, not by CI.
# CI (the apply role) may only launch the node into this subnet and security group.
#
# Nothing listens to the internet: the security group has no ingress rules.
# A public subnet gives outbound access (GitHub for Flux, GHCR, k3s release, SSM)
# without a NAT gateway, which would cost money.

data "aws_availability_zones" "available" {
  state = "available"
}

# Must not overlap the k3s pod (10.244.0.0/16, infra/user_data.sh.tftpl) or service
# (10.43.0.0/16) networks: the VPC DNS resolver is at the VPC base + 2.
resource "aws_vpc" "main" {
  cidr_block           = "10.42.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.project }
}

# The VPC's default security group keeps no rules, so nothing can use it by accident.
resource "aws_default_security_group" "default" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = "${var.project}-default-unused" }
}

resource "aws_internet_gateway" "main" {
  vpc_id = aws_vpc.main.id
  tags   = { Name = var.project }
}

# A public address and no NAT gateway (about 35 USD a month): the node has no ingress rule,
# so nothing listens on it, and it is reached only through Session Manager.
#trivy:ignore:AWS-0164
resource "aws_subnet" "public" {
  vpc_id                  = aws_vpc.main.id
  cidr_block              = "10.42.1.0/24"
  availability_zone       = data.aws_availability_zones.available.names[0]
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.project}-public" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.main.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.main.id
  }
  tags = { Name = "${var.project}-public" }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_security_group" "node" {
  name        = "${var.project}-node"
  description = "k3s node: no inbound, outbound to the internet"
  vpc_id      = aws_vpc.main.id
  tags        = { Name = "${var.project}-node" }
}

# The node pulls from GitHub, GHCR, Docker Hub and the k3s release, and talks to SSM and
# S3: their addresses change, so egress is open. There is no ingress rule.
#trivy:ignore:AWS-0104
resource "aws_vpc_security_group_egress_rule" "node_all" {
  security_group_id = aws_security_group.node.id
  description       = "GitHub (Flux), GHCR, k3s release, AWS SSM, OS updates"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# Account default for new instances in the region: IMDSv2 only, one hop
# (containers on the node cannot reach the instance role's credentials).
# Off by default: project42's bootstrap owns this singleton (checked 2026-12-15: the
# account level is already IMDSv2 required, hop limit 1). The node and the apply role
# enforce the same settings on their own.
resource "aws_ec2_instance_metadata_defaults" "imdsv2" {
  count                       = var.manage_instance_metadata_defaults ? 1 : 0
  http_tokens                 = "required"
  http_put_response_hop_limit = 1
  http_endpoint               = "enabled"
  instance_metadata_tags      = "disabled"
}
