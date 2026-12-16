# project44

Learning project "Brief 4: Restore drill". The plan, phases and decisions are in PLAN.md.
It starts as a copy of project43 (Brief 3) with a fresh history.

This repository is **public**. Every commit on every branch is published and stays in history.

## Security gate

- Run the `public-repo-security` subagent (`.claude/agents/public-repo-security.md`):
  - before the repository is first created on GitHub, and again on the copied project43 tree
    before the first commit;
  - before every `git push`, on the commits being pushed and the working tree;
  - before a commit that touches `.github/workflows/`, `infra/`, `deploy/`, `node/`, `drills/`,
    `tools/`, `app/`, `results/`, `runbooks/`, `.claude/`, `.gitignore` or this file;
  - after a change to the GitHub repository settings (ruleset, environments, Actions permissions).
- Verdict BLOCK: do not commit or push. Tell the owner every BLOCK finding and propose the fix.
- Verdict WARN: tell the owner the findings and push only after the owner agrees.
- Verdict PASS: go ahead, and say in one line that the check passed.
- If the agent reports that a secret is already on GitHub, the first step is to revoke or rotate
  it. Rewriting history comes after and is the owner's decision.
- `pre-commit` (gitleaks with `.gitleaks.toml`) runs on every commit; install it once in WSL with
  `pre-commit install`.

## AWS access

- Claude reads AWS only with the profile `default` (IAM user `claude-ro`, read-only). Claude never
  uses the admin profile, never reads `~/.aws/credentials`, and never runs `terraform apply`,
  `destroy`, `import` or `state` write commands; `.claude/settings.json` and the user settings
  deny them.
- After every Terraform change run `fmt`, `validate` and `plan`. Local `plan` with `claude-ro`
  runs with `-lock=false` (it cannot write the lock). Summarize what the plan creates and
  estimate the monthly cost; prefer the cheap variant.
- Every resource carries the tags `Project=project44` and `ManagedBy`.
- Writes reach AWS through the pipeline (OIDC, environment `infra`, approved by the owner) or are
  run by the owner in their own WSL bash shell with `export AWS_PROFILE=tf-admin`.
- AWS access in CI is OIDC only: no IAM user, no access key, no AWS credential in GitHub Secrets,
  no secret name contains `AWS`. The account has the GitHub OIDC provider (projekt41 owns it).
- Commands for the owner are bash for WSL with `/mnt/c/...` paths.
- Mask 12-digit account IDs in every output shown or saved.

## Database and backups

- Claude never runs the drills, `restore.sh`, `DROP DATABASE`, `aws s3 rm` or `systemctl stop
  rl-backup.timer`, and never reads the Secret `postgres-auth`. The owner runs the drills and reads
  `node/restore.sh` line by line before the first run.
- The database password exists only in the cluster. It is never in git, Terraform, `user_data`,
  an SSM document, a log or `results/`.
- Dumps stay in the backup bucket and, during a restore, in a temporary directory on the node.
  They are never downloaded to a laptop or committed.

## Never commit

- AWS access keys, any token or password, private keys.
- Terraform state, plan files, `*.tfvars` (only `*.tfvars.example`), backend config files.
- A kubeconfig or `k3s.yaml`.
- Database dumps (`*.sql`, `*.sql.gz`, `*.dump`, `*.pgdump`, `*.backup`).
- The owner's personal email address. Commits use the GitHub noreply address set in the local
  git config.
- The AWS account ID, the state bucket's or the backup bucket's name. Workflows read them only
  from secrets.
- Unredacted drill evidence: `results/` holds only output that passed redaction (no account ID,
  ARNs with an account, bucket names, keys, tokens, public IPs, emails, Secret contents, dump
  contents).

## Conventions

- `main` is protected by a ruleset. Work on a branch and merge through a pull request.
- Merge with the rebase method only (`gh pr merge --rebase`). After every merge, check the new
  commits' author emails.
- The environment `infra` accepts deployments only from `main`, with the owner as reviewer.
- Repository files are written in English; Claude talks to the owner in Czech.
- Text a workflow posts itself (PR comment, job summary, issue) is public and not masked; it goes
  through the redaction step.
- Owner-only steps in PLAN.md (AWS account, bootstrap apply, GitHub settings, approvals, drills)
  are not done by Claude unless the owner asks.
