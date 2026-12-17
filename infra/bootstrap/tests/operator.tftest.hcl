# Checks the drill and evidence SSM documents and the operator role without AWS:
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
  # The other roles' policies are not under test here, but the provider validates them
  # as JSON: a mocked random string would fail. The operator policy is checked through
  # the statements of its data source (below), not through this mocked JSON.
  mock_data "aws_iam_policy_document" {
    defaults = {
      json          = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
      minified_json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
  # Computed in a real plan; the statements below name these documents by ARN.
  mock_resource "aws_ssm_document" {
    defaults = {
      arn = "arn:aws:ssm:eu-north-1:123456789012:document/mocked"
    }
  }
}

override_resource {
  target          = aws_ssm_document.drill
  override_during = plan
  values = {
    arn = "arn:aws:ssm:eu-north-1:123456789012:document/project44-rl-drill"
  }
}

override_resource {
  target          = aws_ssm_document.evidence
  override_during = plan
  values = {
    arn = "arn:aws:ssm:eu-north-1:123456789012:document/project44-rl-evidence"
  }
}

# region is pinned: the infra workflow exports TF_VAR_region from a repository variable, which
# is empty before the bootstrap, and an empty value would replace the default.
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

run "drill_document_values" {
  command = plan

  assert {
    condition = toset(jsondecode(aws_ssm_document.drill.content).parameters.Drill.allowedValues) == toset([
      "disk-full", "oom-kill", "bad-release", "restore-db", "silent-stop",
    ])
    error_message = "Drill must allow exactly the five drills."
  }
  assert {
    condition = toset(jsondecode(aws_ssm_document.drill.content).parameters.Step.allowedValues) == toset([
      "prepare", "inject", "restore", "verify", "cleanup",
    ])
    error_message = "Step must allow exactly prepare, inject, restore, verify and cleanup."
  }
  assert {
    condition     = jsondecode(aws_ssm_document.drill.content).parameters.Before.default == "none"
    error_message = "Before must default to none."
  }
}

# The pattern is the one drill.sh checks again. It is tested with RE2, the dialect the
# SSM service and Terraform's regex() share for this simple class of expression.
run "before_pattern" {
  command = plan

  assert {
    condition     = can(regex(jsondecode(aws_ssm_document.drill.content).parameters.Before.allowedPattern, "none"))
    error_message = "Before must accept none."
  }
  assert {
    condition     = can(regex(jsondecode(aws_ssm_document.drill.content).parameters.Before.allowedPattern, "2026-12-17T10:00:00Z"))
    error_message = "Before must accept an ISO UTC time."
  }
  assert {
    condition = alltrue([
      for bad in ["x; id", "2026-12-17 10:00:00", "2026-12-17T10:00:00", "2026-12-17T10:00:00Z; id", "none'", "'none", "", "None", "2026-12-17T10:00:00Z\nid"] :
      !can(regex(jsondecode(aws_ssm_document.drill.content).parameters.Before.allowedPattern, bad))
    ])
    error_message = "Before must reject anything but none or one UTC time."
  }
}

run "drill_command_quotes_every_parameter" {
  command = plan

  assert {
    condition = one(jsondecode(aws_ssm_document.drill.content).mainSteps).inputs.runCommand == [
      "/opt/rl/node/drill.sh '{{ Drill }}' '{{ Step }}' '{{ Before }}'"
    ]
    error_message = "The drill command must be drill.sh with Drill, Step and Before, each in single quotes."
  }
  assert {
    condition     = tonumber(one(jsondecode(aws_ssm_document.drill.content).mainSteps).inputs.timeoutSeconds) >= 900
    error_message = "The document must allow the worst restore (240 s lock wait, load, 5 min verify)."
  }
}

run "evidence_document_values" {
  command = plan

  assert {
    condition = toset(jsondecode(aws_ssm_document.evidence.content).parameters.Profile.allowedValues) == toset([
      "cluster", "pod", "node", "alerts", "changes", "backup",
    ])
    error_message = "Profile must allow exactly the five profiles and backup."
  }
  assert {
    condition = one(jsondecode(aws_ssm_document.evidence.content).mainSteps).inputs.runCommand == [
      "/opt/rl/node/evidence.sh '{{ Profile }}' '{{ Pod }}'"
    ]
    error_message = "The evidence command must be evidence.sh with Profile and Pod in single quotes."
  }
}

run "no_free_form_commands" {
  command = plan

  assert {
    condition = alltrue([
      for d in [aws_ssm_document.drill.content, aws_ssm_document.evidence.content] :
      !strcontains(d, "AWS-RunShellScript") && !strcontains(d, "AWS-StartInteractiveCommand")
    ])
    error_message = "No document may name AWS-RunShellScript or another AWS document."
  }
  assert {
    condition = alltrue([
      for d in [aws_ssm_document.drill.content, aws_ssm_document.evidence.content] :
      alltrue([for s in jsondecode(d).mainSteps : s.action == "aws:runShellScript" && length(s.inputs.runCommand) == 1])
    ])
    error_message = "Each document must run exactly one fixed command."
  }
  assert {
    condition = alltrue([
      for s in data.aws_iam_policy_document.operator.statement :
      !anytrue([for r in concat(s.resources == null ? [] : tolist(s.resources), s.not_resources == null ? [] : tolist(s.not_resources)) : strcontains(r, "AWS-RunShellScript")])
    ])
    error_message = "The operator policy must not name AWS-RunShellScript."
  }
}

# SendCommand is allowed on the two documents and on the project's tagged instances,
# and nothing else; every other document is denied explicitly.
run "operator_send_command_scope" {
  command = plan

  assert {
    condition = one([
      for s in data.aws_iam_policy_document.operator.statement : toset(s.resources) if s.sid == "SendRlDocuments"
      ]) == toset([
      "arn:aws:ssm:eu-north-1:123456789012:document/project44-rl-drill",
      "arn:aws:ssm:eu-north-1:123456789012:document/project44-rl-evidence",
    ])
    error_message = "The operator may send commands with exactly the two documents."
  }
  assert {
    condition = length([
      for s in data.aws_iam_policy_document.operator.statement : s
      if coalesce(s.effect, "Allow") == "Allow" && contains(tolist(s.actions), "ssm:SendCommand")
    ]) == 2
    error_message = "Only two Allow statements (documents, instances) may grant ssm:SendCommand."
  }
  assert {
    condition = one([
      for s in data.aws_iam_policy_document.operator.statement : toset(s.resources) if s.sid == "SendToProjectNode"
    ]) == toset(["arn:aws:ec2:eu-north-1:123456789012:instance/*"])
    error_message = "Instances are reached only through the tagged-instance statement."
  }
  assert {
    condition = one([
      for s in data.aws_iam_policy_document.operator.statement : toset(one(s.condition).values) if s.sid == "SendToProjectNode"
    ]) == toset(["project44"])
    error_message = "Instances must be limited to the tag Project=project44."
  }
  assert {
    condition = length([
      for s in data.aws_iam_policy_document.operator.statement : s
      if s.effect == "Deny" && s.sid == "DenyOtherDocuments" && contains(tolist(s.actions), "ssm:SendCommand")
    ]) == 1
    error_message = "Every other document must stay denied explicitly."
  }
}
