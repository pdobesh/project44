# ---------------------------------------------------------------- drills over SSM
# Two SSM Command documents with fixed parameters, and the role the owner uses to run
# them from the laptop. Created here by the owner, not by CI: the CI apply role gets no
# SSM rights at all. The scripts they call are installed on the node by user_data from
# the commit the session started at (/opt/rl, root only).

resource "aws_ssm_document" "drill" {
  name            = "${var.project}-rl-drill"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "One step of one drill on the ${var.project} node: /opt/rl/node/drill.sh"
    parameters = {
      Drill = {
        type          = "String"
        description   = "The drill."
        allowedValues = ["disk-full", "oom-kill", "bad-release", "restore-db", "silent-stop"]
      }
      Step = {
        type          = "String"
        description   = "The step (prepare and restore exist for restore-db only)."
        allowedValues = ["prepare", "inject", "restore", "verify", "cleanup"]
      }
      Before = {
        type        = "String"
        description = "restore-db restore: restore the newest backup that started before this UTC time; none = the time the inject step stored on the node."
        default     = "none"
        # Checked again by node/drill.sh. A quote, a space or a semicolon never matches,
        # so the value cannot leave the single quotes of the command below.
        allowedPattern = "^(none|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)$"
      }
    }
    mainSteps = [{
      action       = "aws:runShellScript"
      name         = "drill"
      precondition = { StringEquals = ["platformType", "Linux"] }
      inputs = {
        # 900 s: the worst restore waits up to 240 s for a running backup (the lock),
        # then downloads, saves the old database, loads the dump, and the drill waits up
        # to 5 minutes for the app to answer again. The other steps take well under 600 s.
        timeoutSeconds = "900"
        runCommand     = ["/opt/rl/node/drill.sh '{{ Drill }}' '{{ Step }}' '{{ Before }}'"]
      }
    }]
  })
}

resource "aws_ssm_document" "evidence" {
  name            = "${var.project}-rl-evidence"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Read-only evidence from the ${var.project} node: /opt/rl/node/evidence.sh"
    parameters = {
      Profile = {
        type          = "String"
        description   = "What to collect."
        allowedValues = ["cluster", "pod", "node", "alerts", "changes", "backup"]
      }
      Pod = {
        type           = "String"
        description    = "A pod in namespace app (profile pod), otherwise none."
        default        = "none"
        allowedPattern = "^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$"
      }
    }
    mainSteps = [{
      action       = "aws:runShellScript"
      name         = "evidence"
      precondition = { StringEquals = ["platformType", "Linux"] }
      inputs = {
        timeoutSeconds = "120"
        runCommand     = ["/opt/rl/node/evidence.sh '{{ Profile }}' '{{ Pod }}'"]
      }
    }]
  })
}

# The operator role: assumed by the owner's own IAM user only (no account root, no
# GitHub), for an hour at most. It may run only the two documents above, only on
# instances tagged Project=<project>, and read their results.
data "aws_iam_policy_document" "trust_operator" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "AWS"
      identifiers = [var.operator_principal_arn]
    }
  }
}

data "aws_iam_policy_document" "operator" {
  statement {
    sid       = "SendRlDocuments"
    actions   = ["ssm:SendCommand"]
    resources = [aws_ssm_document.drill.arn, aws_ssm_document.evidence.arn]
  }
  statement {
    sid       = "SendToProjectNode"
    actions   = ["ssm:SendCommand"]
    resources = ["${local.ec2_arn}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "ssm:resourceTag/Project"
      values   = [var.project]
    }
  }
  # No resource-level permissions exist for these reads.
  statement {
    sid = "ReadResults"
    actions = [
      "ssm:GetCommandInvocation", "ssm:ListCommandInvocations", "ssm:ListCommands",
      "ssm:DescribeInstanceInformation", "ec2:DescribeInstances",
    ]
    resources = ["*"]
  }
  # Any other document (AWS-RunShellScript, AWS-StartInteractiveCommand, ...) is
  # denied explicitly, whatever else the role might be given later.
  statement {
    sid           = "DenyOtherDocuments"
    effect        = "Deny"
    actions       = ["ssm:SendCommand"]
    not_resources = [aws_ssm_document.drill.arn, aws_ssm_document.evidence.arn, "${local.ec2_arn}:instance/*"]
  }
  statement {
    sid       = "DenySessionsAndDocumentChanges"
    effect    = "Deny"
    actions   = ["ssm:StartSession", "ssm:ResumeSession", "ssm:CreateDocument", "ssm:UpdateDocument*", "ssm:DeleteDocument", "ssm:ModifyDocumentPermission"]
    resources = ["*"]
  }
}

resource "aws_iam_role" "operator" {
  name                 = "${var.project}-rl-operator"
  description          = "Owner: run the ${var.project} drill and evidence SSM documents"
  assume_role_policy   = data.aws_iam_policy_document.trust_operator.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy" "operator" {
  name   = "drill-documents-only"
  role   = aws_iam_role.operator.id
  policy = data.aws_iam_policy_document.operator.json
}
