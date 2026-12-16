# ADR 0003: Drills through SSM documents with allowed values, not a shell

- Status: Accepted
- Date: 2026-12-16 (Phase 4, PR 7; operator deny rules for Claude in PR 8)

## Context

A drill has to change the node and the cluster (fill a disk, kill a pod, break a
Service) and then read evidence from them. The node has no SSH, no open inbound port and
no public kubeconfig. Someone has to run commands as root on it.

The repository is public, and an AI assistant (Claude) works in it with read-only AWS
access. Whatever runs the drills must not become a general way to run anything on the
node, for the owner's mistakes, for a leaked session, or for the assistant.

The options:

1. SSH or a public Kubernetes API: an open port and a long-lived key or kubeconfig.
2. SSM Session Manager or `AWS-RunShellScript`: no open port, but a full root shell for
   whoever holds the role.
3. SSM Command documents of our own, whose parameters take only listed values, and that
   run fixed scripts that are in git.

## Decision

Option 3. The bootstrap (`infra/bootstrap/operator.tf`, applied by the owner) creates two
Command documents:

| Document | Parameters | Runs |
|---|---|---|
| `project44-rl-drill` | `Drill` ∈ {disk-full, oom-kill, bad-release}, `Step` ∈ {inject, verify, cleanup} (`allowedValues`) | `/opt/rl/node/drill.sh` → `drills/<drill>/<step>.sh` |
| `project44-rl-evidence` | `Profile` ∈ {cluster, pod, node, alerts, changes} (`allowedValues`), `Pod` a DNS-1123 label (`allowedPattern`, checked again by the script) | `/opt/rl/node/evidence.sh` |

- The scripts come from git. user_data installs `node/` and `drills/` from the commit
  the session started at into `/opt/rl` (owned by root, read-only for others). Changing a script needs a pull
  request, the `flux` check (shellcheck, a list of forbidden commands, every profile and
  drill run in kind), a merge and a new session.
- The role `project44-rl-operator` is trusted only by the owner's IAM user and lasts at
  most an hour. It may send only these two documents, only to instances tagged
  `Project=project44`. An explicit Deny covers every other document (`AWS-RunShellScript`
  included), sessions and changes to documents.
- No document takes free text. The values that reach the shell are from fixed lists or
  match a pattern that cannot start with `-`.
- The evidence profiles print no environment, no Secrets, no `-o yaml`, no k3s
  configuration and no unfiltered journal, and stay near 4,000 characters (SSM returns the
  output inline). `tools/redact.py` masks what is left before anything reaches
  `results/` (Phase 6).
- The CI roles have no SSM rights. The documents are static, so the bootstrap creates
  them and CI never needs to.
- Claude never runs a drill: `.claude/settings.json` denies the operator profile,
  `sts assume-role` and `tools/drill.py` (PR 8). Drills and evidence are the owner's runs.

## Evidence

- Read-only, as `claude-ro` (2026-12-16): the role trusts only the owner's IAM user, its
  only policy matches the code, both documents match `operator.tf` and are not shared.
- CI (PR 9): every profile and every drill step ran in kind through the same scripts;
  `verify` reported a healthy cluster after each `cleanup`.
- Not yet tested live: that `AWS-RunShellScript` is denied for the role. The owner checks
  it once with a node running (`tools/drill.py check-denied`, Phase 6); until then the
  Deny is checked only by reading the policy.

## Consequences

- Whoever holds the operator role can do exactly 9 drill steps (3 drills × 3 steps) and 5 evidence
  profiles.
  A new drill or profile is a pull request plus a bootstrap apply (for the allowed values)
  plus a new session.
- The steps themselves can still do damage on purpose (fill the disk, break the Service).
  Each drill has a `cleanup` that is safe to run twice and a `verify` that reports
  leftovers; `tools/drill.py` runs `cleanup` if `inject` fails.
- The reads (`ssm:GetCommandInvocation`, `ssm:ListCommands`, `ssm:ListCommandInvocations`,
  `ssm:DescribeInstanceInformation`, `ec2:DescribeInstances`) have no resource-level
  permissions, so the role can read the output of any command in the account. There are
  no others today; a shared account would need another look.
- No interactive debugging on the node. If a drill misbehaves, the owner's options are
  the evidence profiles, a fix through a pull request, or a new session.
- Brief 4 (project44) copies this pattern under its own prefix and adds its steps to the
  allowed values.
