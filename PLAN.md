# Plan: Brief 4 — Restore drill

PostgreSQL in the k3s cluster, backed up every 5 minutes from the node to S3, restored by a
script whose result is measured (RTO and RPO), and an alert that catches a backup job which
stops silently.

Status (2026-12-22): **built, drilled and measured; two acceptance items are open.** The
bootstrap is applied, the GitHub settings and secrets are in place, and `backup-audit` is
green. `restore-db` runs 1, 2 and 5 and both `silent-stop` runs pass. `restore-db` run 3
failed on a fresh node and led to a fix; run 4 failed the same way, because it was made
before the fix was merged
([drills/restore-db/README.md](drills/restore-db/README.md)). Still open: the first expired
dumps (due 2026-12-26; the next scheduled audit is on 2026-12-28) and the owner's
understanding check. The evidence for every item is in
[docs/acceptance-brief4.md](docs/acceptance-brief4.md). The dated paragraphs below are
history.

Status (2026-12-17): **code complete.** Phases 1–8 are merged to `main` (public repository
`pdobesh/project44`), CI is green, and the GitHub settings (ruleset `protect-main`,
environments `infra` and `cleanup`, rebase only) are in place. Open, all owner-run: the
bootstrap apply and the GitHub secrets, one node session with the five drill runs, the
results pull request, the acceptance list (`docs/acceptance-brief4.md`) and the
understanding check. The paragraph below is the history of the planning stage.

Status (2026-12-16): planning, rewritten against the real project43 (Brief 3) design.
Phase 1 done on the code side: project43 `origin/main` at `64af9ec` (Brief 3 Phases 1–6
merged) copied and renamed; repository created and first image built 2026-12-17; the owner's
repository settings, bootstrap apply and first node session are open. Phase 3 (`/items`,
`app/service/db.py`, psycopg pinned) is written; its Deployment env uses an `optional` Secret
reference until Phase 4 removes `optional`.
Phase 2 code is written ahead as new files (`infra/bootstrap/backup.tf`,
`tests/backup.tftest.hcl`): `terraform test` passes 5 runs against the project43
bootstrap with the name changed; nothing applied. Phase 5–6 node scripts are written ahead
(`node/backup-lib.sh`, `rl-backup.sh`, `restore.sh`, `systemd/`): `rl-backup.sh` passes stub
tests in WSL; `restore.sh` has not been run (the owner reads and runs it).
Working folder: `C:\pokusy\project44`. Repository: not created yet; planned
`pdobesh/project44`, **public**.

---

## 0. Where things stand (checked 2026-12-16)

| Fact | Consequence for this brief |
|---|---|
| projekt41 (Brief 1) and project42 (Brief 2) are finished. projekt41 owns the GitHub OIDC provider in the account. | CI uses OIDC like project43: `create_oidc_provider = false`, the immutable `sub` (`repo:pdobesh@<owner id>/project44@<repo id>:…`). No IAM users, no access keys. |
| project43 (Brief 3): Phases 1–5 merged (node on/off, kube-prometheus-stack, alert rules and runbooks, SSM documents and `node/` in PR 7, operator deny rules in PR 8, drills `disk-full`, `oom-kill`, `bad-release` and `node/lib.sh` in PR 9). Phases 6–7 (`tools/drill.py`, `tools/redact.py`, `results/`, owner runs) are not started. | Brief 4 needs Phases 4–6 of Brief 3. project44 is copied from project43 `main` once Phase 6 is merged (Phase 1 below). |
| The owner's AWS account is on the Free plan, created 2026-11-09; the plan ends after six months or when the credit is used up. | Everything up to and including Brief 5 must be finished before **2027-05-09**. Nothing permanent lives in the account except the backup bucket, which holds at most seven days of data. |
| An AWS-managed SCP allows only `eu-north-1`. | Region `eu-north-1` everywhere. |
| project43 node: AL2023 on `m7i-flex.large` (8 GiB), k3s v1.37.3+k3s1, IMDSv2 with hop limit 1, no ingress, Session Manager only; every `session.py start` is a fresh node at the commit of that run (`user_data_replace_on_change`). | PostgreSQL, the service, Flux and the monitoring stack fit. A fresh node every session means the database volume is always new: S3 is the only copy that survives a session. |
| The local default AWS profile is `claude-ro` (read-only). `tf-admin` and `project43-rl-operator` are the owner's. | Claude writes code and runs `plan`. The owner applies the bootstrap and runs the drills. |
| aws_devops (older course): OIDC only, no IAM users with access keys (checked 2026-12-16). | Nothing in this brief depends on it. |

---

## 1. Target picture

```
GitHub (public repo project44)                  AWS eu-north-1
┌────────────────────────────────────┐          ┌───────────────────────────────────────────┐
│ PR   → infra.yml plan (plan role)  │   OIDC   │ infra/bootstrap  (owner, local state)     │
│ main → infra.yml apply (env infra) │ ───────► │   state bucket, network, IAM roles,       │
│ session.yml start|stop (env infra) │          │   SSM documents, rl-operator,             │
│ reaper.yml nightly (env cleanup)   │          │   backup bucket project44-backup-<acct>   │
│ app.yml → GHCR image by digest     │          │   + node policy: put/get/list postgres/*  │
│ backup-audit.yml weekly, read-only │          │ infra/ (CI): the node only                │
└────────────────────────────────────┘          └───────────────────────────────────────────┘
          ▲ Flux pulls deploy/                          ▲ aws s3 cp with the instance profile
┌─────────┴───────────────────────── k3s node (one EC2, fresh every session) ──────────────┐
│ ns app:  service /health /metrics /work /items ──► ns db: postgres-0, PVC 2 Gi local-path │
│ ns monitoring: Prometheus, Alertmanager, Grafana   ns monitoring-node: node-exporter      │
│ host: rl-backup.timer (5 min) → /opt/rl/node/rl-backup.sh                                 │
│         k3s kubectl exec postgres-0 -- pg_dump | gzip → sha256 → s3api put-object (new)   │
│         success → /var/lib/node_exporter/textfile/rl_backup.prom                          │
│       user_data: openssl rand → Secret postgres-auth in db and app                        │
│       /opt/rl/node/restore.sh: newest backup before T → psql into app_restore → swap      │
└───────────────────────────────────────────────────────────────────────────────────────────┘
Owner laptop ── profile project44-rl-operator ── ssm:SendCommand ──► project44-rl-drill
               tools/drill.py restore-db | silent-stop                project44-rl-evidence
               → results/*.json, results/evidence/<run>/ (redacted)
```

Nothing listens on the internet. Pods have no AWS credentials (hop limit 1). The only AWS
credential on the node is the instance profile; for S3 it can write and read one prefix of
one bucket and delete nothing.

---

## 2. What Brief 4 takes from Brief 3

Brief 4 starts when Brief 3 Phase 6 is merged in project43 `main`. Check each row against that
commit in Phase 1; where a name differs, adapt this plan's name, not the design.

| From project43 | Interface Brief 4 relies on |
|---|---|
| `infra/bootstrap/` | Owner-applied, local state. State bucket `<project>-tfstate-<acct>`, network, roles `<project>-gha-plan` / `-gha-apply` / `-gha-cleanup` (OIDC, envs `infra` and `cleanup`), node role and instance profile `<project>-node` (Session Manager only), `operator.tf` (SSM documents, `<project>-rl-operator`), monthly budget. The apply role has no IAM, S3-bucket or SSM rights. |
| `infra/` | The node only: `node_enabled`, `git_commit` from `github.sha`, `user_data.sh.tftpl` (k3s, Flux, `/opt/rl` from the session's commit, `/var/lib/node_exporter/textfile`, Secret `grafana-admin` from `openssl rand`). |
| Workflows | `infra.yml`, `session.yml`, `reaper.yml`, `app.yml`, `gitops.yml` (kind), `verify-digest.yml`, `monitoring.yml` (promtool), `secrets-scan.yml`, and the Phase 6 `drills.yml` / `docs.yml` if they exist. |
| `deploy/` | Flux Kustomizations `flux-system`, `policy`, `app`, `monitoring`, `alerts`; narrow reconcilers (`app-reconciler`, `monitoring-reconciler`); admission policies digest-only and ClusterIP-only on labelled namespaces; node-exporter in `monitoring-node` with the textfile directory mounted read-only at `/host/textfile`. |
| `node/`, `drills/` | `drill.sh <drill> <step>` (lock, exit codes 2/3/4), `evidence.sh <profile> <pod>` (JSON lines, ~4,000 characters), `lib.sh` (`emit`, `section`). |
| `tools/` | `session.py start|stop|status`, `drill.py` (boto3, profile `<project>-rl-operator`), `redact.py`, `results_table.py`. |
| Docs | `runbooks/<alert-in-kebab-case>.md`, `results/` record format, `docs/adr/0003-…`, `docs/learning-log.md`, CLAUDE.md push gate. |

If Brief 3 ends without `drill.py` or `redact.py`, Phase 6 here builds them in the shape
project43/PLAN.md Phase 6 describes, before the Brief 4 drill code.

---

## 3. Decisions

| # | Topic | Decision | Why |
|---|---|---|---|
| D1 | Repository | Public `pdobesh/project44`: `git archive` of project43 `main` (tracked files only: no `.terraform/`, state, tfvars or `gh_commands` output), fresh history, `project43` → `project44` everywhere. project44's own `CLAUDE.md`, `.claude/`, `.gitignore`, `.gitleaks.toml`, `.pre-commit-config.yaml`, `.gitattributes` and this file are kept. | One repository per brief; Flux syncs one repository, so the database, drills and runbooks must be in it. |
| D2 | CI access to AWS | OIDC only, as project43: the existing provider, roles `project44-gha-plan` (PRs), `-gha-apply` (env `infra`: main only, owner approves) and `-gha-cleanup` (env `cleanup`), immutable `sub`. Secrets `PLAN_ROLE_ARN`, `TF_STATE_BUCKET`, `APPLY_ROLE_ARN` (env `infra`), `CLEANUP_ROLE_ARN` (env `cleanup`), and for the Phase 8 audit `AUDIT_ROLE_ARN` and `BACKUP_BUCKET`. No secret name contains `AWS`. | No long-lived keys. |
| D3 | Where the bucket lives | In `infra/bootstrap/backup.tf`, applied by the owner, with `prevent_destroy`. The CI roles get no right on it and still no IAM right. A separate read-only role `project44-gha-audit`, trusted only for `repo:pdobesh@<owner id>/project44@<repo id>:ref:refs/heads/main`, may read its configuration and list keys (Phase 8), never `s3:GetObject`. | The bucket must outlive every session and every reaper run. A merged pull request, even with an approved apply, cannot change the node's S3 rights, the bucket policy or the lifecycle. |
| D4 | Bucket name | `project44-backup-<acct>`, computed in the bootstrap from `aws_caller_identity`. Never written in git, a tfvars file or a workflow; the node derives it the same way (D12). | Bucket names are global; the account ID makes it unique. The name contains the account ID, so it is never committed. |
| D5 | Bucket settings | Versioning `Enabled`; SSE-S3 (`AES256`); public access block, all four `true`; ownership `BucketOwnerEnforced`; bucket policy: (1) `Deny` when `aws:SecureTransport = false`; (2) `Deny s3:PutObject` without an `If-None-Match` header (`Null` condition on `s3:if-none-match`) for every principal except the admins, so the node can only create objects, never overwrite them; (3) `Deny s3:GetObject`, `s3:GetObjectVersion` for every principal except the node role and the admins (dumps hold application data); (4) `Deny` object deletes, `s3:DeleteBucket`, and changes to the policy, lifecycle, versioning, encryption, public access block, ownership, replication, inventory, Object Lock, logging and notifications for every principal except the admins. Admins = `operator_principal_arn` plus `backup_extra_admin_arns` (gitignored tfvars); whoever applies the bootstrap must be one of them. The account root can always remove a bucket policy, so a lock-out is recoverable. | The brief's settings. In a versioned bucket an overwrite turns the old data into a noncurrent version, which D6 deletes after a day: without (2) the node could erase its backups by overwriting them. (2)–(4) hold even if a role gets broader rights later; lifecycle expiration is not affected by bucket policies. |
| D6 | Lifecycle | Rule 1 (whole bucket): `expiration { days = 7 }`, `noncurrent_version_expiration { noncurrent_days = 1 }`, `abort_incomplete_multipart_upload { days_after_initiation = 1 }`. Rule 2: `expiration { expired_object_delete_marker = true }`. `depends_on` the versioning resource. | In a versioned bucket, expiring the current version only adds a delete marker; the data version becomes noncurrent and needs its own rule; a lone delete marker needs the second rule (S3 refuses `days` and `expired_object_delete_marker` in one rule). |
| D7 | Node S3 permissions | Inline policy `backup-objects` on `project44-node` (bootstrap): `s3:PutObject`, `s3:GetObject` on `arn:aws:s3:::project44-backup-<acct>/postgres/*`; `s3:ListBucket` on the bucket with `StringLike s3:prefix = postgres/*`; explicit `Deny s3:DeleteObject*` on the bucket. Nothing on the state bucket. | The brief: put, get and list on the backup prefix only. With D5 (2) a compromised node can neither delete nor overwrite an existing backup; it can only add new objects, which `restore.sh` checks (D17). |
| D8 | Object layout | `postgres/app/app-<UTC yyyymmddTHHMMSSZ>.sql.gz` and `….sql.gz.sha256`; safety dumps before a restore under `postgres/pre-restore/`. Never a mutable `latest` key; overwrites are refused by the bucket policy (D5). | Keys sort by time, so "newest before T" is a list and a sort; no noncurrent versions in normal operation. |
| D9 | Dump format | `pg_dump --format=plain --no-owner --no-privileges` through `gzip -9`; restore with `psql -v ON_ERROR_STOP=1 --single-transaction` into a new database `app_restore`, then `app` is dropped and `app_restore` renamed to `app`. | Readable with `zcat`; the owner reads the restore line by line. A failed load changes nothing (the old `app` stays), and the app, which creates its table on first use, cannot put an empty table into the database being loaded. |
| D10 | PostgreSQL | Official `postgres` image, major 18, pinned **by digest** in `deploy/db/`. Namespace `db` (`enforce: restricted`, label `policy/digest-only`), in `deploy/namespaces/`. Flux Kustomization `db` (depends on `policy`) runs as `db-reconciler`: StatefulSets, Services and NetworkPolicies in `db`, read pods. One replica `postgres-0`, PVC 2 Gi `local-path`, database `app`, role `app`. NetworkPolicy: ingress to 5432 only from namespace `app`. | The brief. The image's `PGDATA` layout changed in 18; check it when pinning. **Accepted risk (owner, 2026-12-17):** the service connects as the image's bootstrap superuser `app`; a second, non-superuser role is what production would do, but here every restore would have to repeat its grants. No egress NetworkPolicy either. Both go into ADR 0004. |
| D11 | Password | Generated on the node by `user_data` once Flux has created the namespaces `db` and `app` (same pattern as `grafana-admin`): `umask 077`, `openssl rand` into a root-only file under `/run`, `kubectl create secret generic postgres-auth --from-file=POSTGRES_PASSWORD=…` in both namespaces, file removed by a `trap` on every exit path. Never an argument, never printed, no `set -x`. Every session generates a new one; a dump holds no passwords. Backup and restore never read it: `pg_dump` and `psql` run inside the pod over the local socket. In CI (kind), `gitops.yml` creates its own random Secret. | The brief: never in git or the state. Terraform never sees the value. |
| D12 | Node scripts | `node/rl-backup.sh`, `node/restore.sh`, their shared `node/backup-lib.sh`, `node/systemd/rl-backup.{service,timer}`, installed by `user_data` from the session's commit like Brief 3's `/opt/rl` (no SHA pin, no tfvars). The node finds the bucket from its own identity: `aws sts get-caller-identity` (needs no permission) gives the account, the bucket is `project44-backup-<account>`. Not from IMDS: Brief 3's CI check forbids the metadata address in node scripts. AWS CLI v2 from the AL2023 repository if it supports `s3api put-object --if-none-match`; otherwise a pinned AWS CLI v2 with its signature checked. Every script runs with `set -euo pipefail`. Errors of `aws` and `psql` are captured and printed only through a filter that masks 12-digit numbers, the bucket name, instance IDs and IPv4 addresses; `psql` runs with `-q` and `VERBOSITY terse`, and its `CONTEXT` lines (which can quote a data row) are dropped. The timer is enabled at the end of `user_data`. | One source of truth (the commit), nothing to keep in sync, nothing secret or account-specific in git, in the journal or in the run log `/var/lib/rl-backup/runs.jsonl` (last 200 lines), which the evidence profile reads instead of the journal (Brief 3's CI check forbids `journalctl` in node scripts). |
| D13 | Metric | `rl_backup_last_success_timestamp_seconds` (Unix time as the **value**), `rl_backup_last_size_bytes`, `rl_backup_last_duration_seconds`, no labels, written atomically (`.tmp` then `mv`) to `/var/lib/node_exporter/textfile/rl_backup.prom`, only on success. | The textfile collector ignores sample timestamps, so the age comes from the value. A failed run leaves the old value, which is what the alert measures. |
| D14 | Alert | `BackupTooOld` in `deploy/alerts/`: `(time() - rl_backup_last_success_timestamp_seconds > 900) or (absent(rl_backup_last_success_timestamp_seconds) and on() (time() - node_boot_time_seconds > 1200))`, `for: 1m` (monitoring.yml requires 1m for every alert), `severity: warning`, `runbook_url` → `runbooks/backup-too-old.md`. promtool tests: fires 1 min after the age passes 900 s, fires when the metric is missing 20 min after boot, does not fire on a fresh node before the first backup. | The brief (older than 15 minutes, or absent). Without the boot guard every fresh node would page before its first backup. |
| D15 | RPO, RTO, data check | RPO = `T_disaster − T_backup`, where `T_backup` is the dump start in the key of the backup that was restored. RTO = `T_verified − T_disaster`, where `T_verified` is the first moment the app's `/items/checksum` returns 200 with the checksum of the restored backup. The step `prepare` writes rows and waits for the next successful backup, then records that state; `inject` writes five more rows ("late rows", after the backup), records, then drops the database. A pass means: restored checksum = `prepare`'s checksum and `rows_lost` = the late rows. | Numbers mean the same in every run, nothing is measured by hand, and the loss the RPO allows is visible as rows. |
| D16 | Targets | RPO target 5 min (the timer interval); RTO target 15 min on a running node, 30 min with a fresh node (includes two owner approvals, recorded separately). | Targets exist before the drill, otherwise every result passes. Worst-case RPO is the interval plus the dump duration. |
| D17 | Restore safety | `restore.sh --before <ISO UTC> [--yes]`: `--before` must match `^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$`; without `--yes` it prints the backup it would use and exits 2. It stops `rl-backup.timer`, waits for a running backup to finish (a lock both scripts take), from an `EXIT` trap releases the lock, starts the timer again if it was running and removes its `mktemp -d` directory; takes candidates only from `postgres/app/`, checks every key against `^postgres/app/app-[0-9]{8}T[0-9]{6}Z\.sql\.gz$` and skips a key whose `LastModified` is more than 10 minutes away from the time in its name (a back-dated object); stops on a listing with a key twice or a line that is not `key<TAB>time` (a key name with a tab or newline can fake another key's line), and checks the chosen dump's `LastModified` again from the download; verifies the `.sha256` (exactly one line naming that file), the gzip stream and pg_dump's completion line before touching the database; dumps the current database to `postgres/pre-restore/` if it exists; loads into a new database `app_restore` in one transaction, then drops `app` and renames `app_restore` to `app` (from the `postgres` maintenance database); prints rows and checksum. Running it twice gives the same database. There is no default for `--before`: without it the script exits 2, never restores "to now". | The brief: safe to run twice. Without the timer stop, a dump of a half-restored database could become the newest backup. Without `--before`, a fresh node would restore its own empty dumps. |
| D18 | Drills | Through Brief 3's SSM documents, extended in `operator.tf`: `project44-rl-drill` gets `Drill` += `restore-db`, `silent-stop`; `Step` += `prepare`, `restore`; new parameter `Before` (default `none`, `allowedPattern ^(none|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)$`), checked again in `drill.sh`. `project44-rl-evidence` gets profile `backup`. `project44-rl-operator` is unchanged (these two documents only, instances tagged `Project=project44`, no `AWS-RunShellScript`, no sessions). `tools/drill.py` drives both drills. | No free-form command reaches the node. Brief 5 reads the `backup` profile as its `backup_status`. |
| D19 | Evidence | As Brief 3: raw output in `results/raw/` (gitignored); only `tools/redact.py` output in `results/evidence/<run>/`; records hold no instance IDs (`instance_changed: true` instead), no bucket name, no object contents. | Evidence is public. |

---

## 4. Open decision for the owner

**O1 — Alertmanager receiver** (project43 decision D1 deferred it to this brief). The brief
does not require one: detection time is read from Prometheus (`ALERTS`), as in Brief 3.

| Option | Cost |
|---|---|
| (a) **None** (recommended) | Nothing new. The owner sees alerts through `rl-evidence alerts` and Grafana. |
| (b) E-mail through SNS: a small relay on the node host receives Alertmanager's webhook and calls `sns:Publish` with the instance profile; the owner confirms the e-mail subscription | One more host service, `sns:Publish` on one topic for the node role, any pod can reach the relay (rate limit needed). |
| (c) A push service (ntfy) or SES SMTP | Needs a secret URL or SMTP credentials (an IAM access key) in the cluster: rejected. |

Default if the owner does not decide before Phase 7: (a). No other choice was made, so (a)
applies: there is no receiver.

---

## 5. Owner-only tasks

Claude does not do these unless the owner asks.

- **Before Phase 1:** Brief 3 Phase 6 merged; the Free plan credit left is known (Billing →
  Credits) and covers about ten more two-hour sessions.
- **Phase 1:** create the public repository (e-mail privacy on), ruleset (PR only, rebase
  merge only, no force push, no deletion, required checks as in project43), environments
  `infra` (reviewer: owner, branch `main`) and `cleanup` (branch `main`), Actions
  `GITHUB_TOKEN` read-only, fork workflows need approval. Bootstrap apply as `tf-admin`, then
  the printed `gh` commands. `~/.aws/config` block for `project44-rl-operator`.
  `pre-commit install` in WSL.
- **Phase 2:** bootstrap apply (backup bucket, node policy, audit role, documents);
  `gh secret set BACKUP_BUCKET` and `AUDIT_ROLE_ARN` from the outputs.
- **Every session:** approve `session.yml` and `infra.yml` runs.
- **Phase 6:** read `node/restore.sh` line by line before the first run; run `restore-db`
  three times.
- **Phase 7:** run `silent-stop` twice.
- **End of the brief:** understanding check (section 11).
- **When Brief 5 is done, by 2027-04-30 at the latest** (decided 2026-12-22): empty and delete
  the backup bucket. What to do before and after it is in
  [docs/acceptance-brief4.md](docs/acceptance-brief4.md).

---

## 6. Repository layout (new or changed against project43)

```
.
├── .github/workflows/
│   ├── gitops.yml               # + db namespace in kind, random postgres-auth, /items round trip
│   ├── verify-digest.yml        # + deploy/db: only docker.io/library/postgres by digest
│   ├── monitoring.yml           # + promtool tests for BackupTooOld
│   └── backup-audit.yml         # NEW: weekly + manual, role project44-gha-audit, read-only
├── infra/
│   ├── bootstrap/
│   │   ├── backup.tf            # NEW: bucket, policy, lifecycle, node policy backup-objects
│   │   ├── operator.tf          # + drills restore-db, silent-stop; steps prepare, restore; Before; profile backup
│   │   └── tests/backup.tftest.hcl
│   └── user_data.sh.tftpl       # + Secret postgres-auth, rl-backup units, timer enabled
├── node/
│   ├── backup-lib.sh  rl-backup.sh  restore.sh
│   ├── systemd/rl-backup.service  systemd/rl-backup.timer
│   └── evidence.sh              # + profile backup
├── drills/
│   ├── restore-db/              # prepare inject restore verify cleanup .sh, expected.json, README.md
│   └── silent-stop/             # inject verify cleanup .sh, expected.json, README.md
├── deploy/
│   ├── namespaces/db.yaml       # NEW
│   ├── policy/db-reconciler.yaml
│   ├── db/                      # NEW: statefulset, service, networkpolicy, kustomization
│   ├── flux-system/gotk-sync.yaml   # + Kustomization db, ignore list
│   ├── app/deployment.yaml      # + PG* env, PGPASSWORD from Secret postgres-auth
│   └── alerts/rules.yaml        # + BackupTooOld (written with Phase 5, in the same rule file)
├── app/service/db.py  app/service/main.py (+ /items)  app/requirements.txt (+ psycopg)
├── tests/alerts/alerts.test.yaml  # + five BackupTooOld cases
├── tools/drill.py               # + flows restore-db and silent-stop
├── results/                     # records + evidence/<run>/
├── runbooks/restore-db.md  runbooks/backup-too-old.md
├── docs/adr/0004-node-level-backup.md
├── PLAN.md
└── README.md                    # + Disaster recovery section
```

---

## 7. Phases

Each phase is one pull request with a checkpoint. CI green before merge, the security agent
before every push, rebase merge.

### Phase 1 — Copy, repository, first session

- Copy without overwriting this folder's own files (D1), in WSL:
  ```bash
  git -C /mnt/c/pokusy/project43 archive origin/main | tar -x -C /mnt/c/pokusy/project44 \
    --exclude=CLAUDE.md --exclude=PLAN.md --exclude=.claude --exclude=.gitignore \
    --exclude=.gitleaks.toml --exclude=.pre-commit-config.yaml --exclude=.gitattributes
  ```
  Copy the kept files aside first and compare them afterwards (`diff -r`): they must be unchanged.
- Rename: `project43` → `project44` in Terraform defaults (`project`, `git_repository`),
  `gotk-sync.yaml`, node name and log paths in `user_data`, `ghcr.io/pdobesh/project44`,
  the `verify-digest` signer identity, `runbook_url`s, `session.py`, `drill.py`, READMEs.
  `git grep -n project43` afterwards shows only history notes ("copied from").
- Security agent on the copied tree before the first commit (CLAUDE.md gate): no leftover
  `project43` in trust policies, Flux source, signer or IAM conditions.
- Owner: section 5, Phase 1.

**Checkpoint:** `session.py start` → node Ready, Flux syncs `project44`, Kustomizations
`app`, `monitoring` and `alerts` Ready; `rl-evidence cluster` runs through
`project44-rl-operator`; `session.py stop` leaves no instance.

### Phase 2 — Backup bucket and node permissions (bootstrap)

`infra/bootstrap/backup.tf`:
- `aws_s3_bucket` (D4) with `lifecycle { prevent_destroy = true }`,
  `aws_s3_bucket_ownership_controls`, `aws_s3_bucket_public_access_block`,
  `aws_s3_bucket_versioning`, `aws_s3_bucket_server_side_encryption_configuration`,
  `aws_s3_bucket_policy` (D5), `aws_s3_bucket_lifecycle_configuration` (D6).
- `aws_iam_role_policy "node_backup"` on `aws_iam_role.node` (D7), every statement with a
  comment saying why.
- Role `project44-gha-audit` (D3): trust exactly the `main` ref of this repository; read the
  bucket's versioning, encryption, public access block, ownership, policy and lifecycle, and
  `s3:ListBucket`; nothing else.
- Outputs: `backup_bucket` and `audit_role_arn` (for the owner's `gh secret set`, never
  printed in CI).

`infra/bootstrap/tests/backup.tftest.hcl` (`mock_provider "aws"`, `command = plan`):
versioning `Enabled`; SSE `AES256`; four public access block flags; lifecycle `days == 7`
and `noncurrent_days == 1` and the delete-marker rule; bucket policy contains
`aws:SecureTransport`, the create-only deny for the node role and the delete and
configuration deny; audit role trusts only `backup-audit.yml` on `main` and reads no objects; node policy has no `Delete` allow, its object
resource ends in `/postgres/*`, its list condition is `postgres/*`.

`terraform fmt`, `validate`, `test`, and `plan -lock=false` as `claude-ro`; summary and cost
estimate for the owner.

**Checkpoint:** owner applies; as `claude-ro`: `get-bucket-versioning`, `get-bucket-encryption`,
`get-public-access-block`, `get-bucket-policy`, `get-bucket-lifecycle-configuration` show
D5–D6; `iam get-role-policy --role-name project44-node --policy-name backup-objects` has no
delete allow. Outputs shown to the owner are masked (`<acct>`).

### Phase 3 — Service: `/items`

- `app/service/db.py`: connection from libpq variables (`PGHOST`, `PGPORT`, `PGUSER`,
  `PGPASSWORD`, `PGDATABASE`), one connection per request (survives a restore without
  restart); `CREATE TABLE IF NOT EXISTS items (id bigserial PRIMARY KEY, name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now())` on first use, retried until the database
  answers.
- `POST /items` `{"name": "…"}` (1–200 characters) → 201 and the row; `GET /items?limit=N`
  (1–1000, default 100) ordered by id; `GET /items/checksum` →
  `{"rows": n, "max_id": k, "checksum": "…"}` from
  `SELECT count(*), coalesce(max(id), 0), coalesce(md5(string_agg(id || ':' || name || ':' || extract(epoch from created_at)::text, ',' ORDER BY id)), 'empty') FROM items`.
  The drill scripts use the same query through `psql`. SQL only with psycopg parameters
  (`%s`), never f-strings. A database error → 500 with a fixed message, never connection
  details. `/health` stays process-only.
- `psycopg[binary]` pinned with hashes; tests with a fake connection, one integration test
  skipped unless `PGHOST` is set (`gitops.yml` sets it in kind).
- `deploy/app/deployment.yaml`: `PGHOST=postgres.db.svc.cluster.local`, `PGUSER=app`,
  `PGDATABASE=app`, `PGPASSWORD` from `secretKeyRef` `postgres-auth` / `POSTGRES_PASSWORD`.

**Checkpoint:** `pytest` green; `app.yml` publishes and attests the new digest; the digest
bump PR passes `verify-digest`. Phase 3 reads `PGPASSWORD` from `postgres-auth`; Phase 4 made it required
(no `optional`), so a missing Secret holds the pod in CreateContainerConfigError instead of
starting it without a password.

### Phase 4 — PostgreSQL and the password

- `deploy/namespaces/db.yaml`, `deploy/policy/db-reconciler.yaml`, Kustomization `db` in
  `gotk-sync.yaml` (`dependsOn: policy`, `serviceAccountName: db-reconciler`), `/deploy/db/`
  in the GitRepository ignore list.
- `deploy/db/statefulset.yaml`: image by digest (D10); `POSTGRES_DB=app`, `POSTGRES_USER=app`,
  `POSTGRES_PASSWORD` from `secretKeyRef`; `volumeClaimTemplates` 2 Gi `local-path`;
  `runAsUser/runAsGroup/fsGroup 999`, `runAsNonRoot`, `allowPrivilegeEscalation: false`,
  `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, `readOnlyRootFilesystem: true`
  with `emptyDir` on `/var/run/postgresql` and `/tmp`; requests/limits 256 Mi / 1 Gi;
  readiness and liveness `pg_isready -U app`; `automountServiceAccountToken: false`.
  `service.yaml` (ClusterIP `postgres`, 5432), `networkpolicy.yaml` (D10).
- `user_data.sh.tftpl` (D11), after the `grafana-admin` block:
  ```
  wait for namespaces db and app (Flux "policy")
  (umask 077; pw=$(mktemp -p /run); trap 'rm -f -- "$pw"' EXIT
   openssl rand -base64 32 | tr -d '\n' > "$pw"
   for ns in db app: create Secret postgres-auth from the file)
  ```
  `user_data` runs once, on a fresh node, so neither Secret exists yet. If either create
  fails, `user_data` stops with an error in the bootstrap log and the owner starts a new
  session (a new node, a new password); a partial state is never repaired by reading the
  other Secret.
- `gitops.yml`: namespace `db` in kind, a random `postgres-auth` from `openssl rand` (never
  printed), postgres Ready, `POST`/`GET /items` round trip, NetworkPolicy denies a pod in
  another namespace. `verify-digest.yml`: `deploy/db` may use only
  `docker.io/library/postgres@sha256:…`.
- As built (details the bullets above leave open): image `18.7-trixie` (Debian: the user is
  uid 999), the volume is mounted on `/var/lib/postgresql` with `PGDATA` set to the 18
  default `/var/lib/postgresql/18/docker`; a `startupProbe` (same `pg_isready`) keeps the
  liveness probe away from `initdb`; the image's default `pg_hba` (initdb) trusts the local
  socket and the entrypoint appends `scram-sha-256` for TCP. kind names its StorageClass
  `standard`, so `gitops.yml` adds `local-path` (same provisioner). The NetworkPolicy check
  runs `pg_isready` from two namespaces; if kind's CNI does not enforce NetworkPolicy
  (checked by emptying the rules for a moment), the step prints a warning and records "not
  verified" instead of a pass.

**Checkpoint (next session):** `rl-evidence cluster` shows `postgres-0` Running and the app
Ready; `pg_dump` through `k3s kubectl exec` needs no password (the official image trusts its
local socket; Phases 5 and 6 rely on it, the owner checks it once); a `POST /items` from inside the cluster survives `postgres-0` deletion (PVC);
`git grep -n POSTGRES_PASSWORD` shows only `secretKeyRef` references and documentation;
`terraform show` of the node state contains no password.

### Phase 5 — Backup at node level

- `node/rl-backup.sh` with `node/backup-lib.sh`: `set -euo pipefail`; bucket from `sts get-caller-identity` (D12);
  `ts=$(date -u +%Y%m%dT%H%M%SZ)`; `mktemp -d` with a cleanup trap; wait up to 60 s for
  `postgres-0` Ready;
  `k3s kubectl -n db exec postgres-0 -c postgres -- pg_dump -U app --no-password --format=plain --no-owner --no-privileges app | gzip -9 > "$tmp/app-$ts.sql.gz"`;
  refuse a dump that fails `gzip -t` or lacks pg_dump's completion line (no size floor: an empty
  database dumps to a few hundred bytes); a lock shared with `restore.sh`; `sha256sum` → `.sha256`; `aws s3api put-object --if-none-match '*'`
  for both into `postgres/app/` (D5 refuses anything else); then the three metrics (D13). Any failure exits non-zero,
  leaves the metric untouched and shows in the journal and the run log (D12). Errors go through
  the D12 filter; nothing prints a password or the bucket name.
- `node/systemd/rl-backup.service`: `Type=oneshot`, `ExecStart=/opt/rl/node/rl-backup.sh`,
  `TimeoutStartSec=180`, `Nice=10`, `NoNewPrivileges=yes`, `PrivateTmp=yes`,
  `ProtectSystem=strict` with `ReadWritePaths=/var/lib/node_exporter/textfile` and
  `StateDirectory=rl-backup`, `ProtectHome=yes`, `HOME=/var/lib/rl-backup` (kubectl cache). An
  option that breaks `k3s kubectl` on the node is dropped with a comment saying why.
- `node/systemd/rl-backup.timer`: `OnBootSec=4min`, `OnUnitActiveSec=5min`, `AccuracySec=10s`.
- `user_data`: install the units from `/opt/rl/node/systemd/`, `systemctl enable --now
  rl-backup.timer` at the end.
- `node/evidence.sh` profile `backup`: timer state and next run, last 20 lines of
  the run log `/var/lib/rl-backup/runs.jsonl`, newest 5 keys with size and `LastModified` (keys only, no
  bucket name), the metric file; the run log is masked when written (D12). Within the ~4,000-character budget. Document change in
  `operator.tf` (D18) for the owner's bootstrap apply.

**Checkpoint (session):** within 10 minutes of `session.py start` the `backup` profile shows
the first pair of objects, and a new pair every 5 minutes; Prometheus has
`rl_backup_last_success_timestamp_seconds` increasing; the journal has no password and no
bucket name. `aws iam simulate-principal-policy` for the role `project44-node` (as
`claude-ro`, read-only) shows `s3:DeleteObject` denied and `s3:GetObject` outside `postgres/`
denied; with the bucket policy as resource policy, `s3:PutObject` on an existing key without
`s3:if-none-match` is denied (if `claude-ro` may not run the simulator, the owner runs it).
Record the time of the first backup after boot in the learning log.

### Phase 6 — Drill `restore-db`

`drills/restore-db/` (run by `drill.sh`, JSON lines with node timestamps):
- `prepare`: insert 20 rows (`drill-<ts>-<n>`) with `psql` in the pod; wait for the next
  successful backup (metric value moves, at most 6 min); print `backup_key`, `backup_at`,
  `rows`, `max_id`, `checksum` (= the content of that backup).
- `inject`: insert 5 late rows; print `rows_before`, `max_id_before`, `checksum_before`,
  `disaster_at`; `DROP DATABASE app WITH (FORCE)` from the `postgres` database. `/items` now
  answers 500.
- `restore`: `/opt/rl/node/restore.sh --before <Before or disaster_at recorded by inject> --yes`;
  then poll the app's `/items/checksum` through its ClusterIP every 2 s (at most 5 min);
  print `restore_started_at`, `backup_key`, `rows_after`, `checksum_after`, `verified_at`.
  Without `Before` it uses the `disaster_at` that `inject` stored on this node; with neither
  (a fresh node, or no inject) it exits 2.
- `verify`: print the current rows, max id and checksum (read-only).
- `cleanup`: make sure `rl-backup.timer` is active; remove the drill's state file.

`node/restore.sh` (D17), the file the owner reads line by line before the first run.

`tools/drill.py restore-db [--run N] [--fresh-node]`: `prepare` → (run 2: wait 4 min) →
`inject` → (fresh node: `session.py stop`, `session.py start`, wait for `postgres-0` and the
app in `rl-evidence cluster`, note both approvals' waiting time from the workflow runs) →
`restore` (with `Before` on a fresh node) → `verify` → `cleanup`. Computes RPO and RTO (D15),
`rows_lost = rows_before − rows_after`, `verdict = pass` when `checksum_after` equals
`prepare`'s checksum and `rows_lost` equals the late rows. Evidence: `rl-evidence backup`
and `cluster` before and after, redacted.

Three runs (owner):
1. warm node, `inject` right after `prepare` (RPO ≈ seconds to a minute);
2. warm node, `inject` 4 minutes after the backup (RPO close to 5 min, the honest number);
3. `--fresh-node` (RTO dominated by node start, Flux and the approvals).

**Checkpoint:** three records with `verdict: pass`, RPO > 0 in each, run 3 with
`fresh_node: true` and `instance_changed: true`; `restore` run a second time on the warm node
leaves the checksum unchanged and adds a `pre-restore` object (the first restore has nothing
to save, because `inject` dropped the database).

As run (2026-12-18 and 2026-12-21): five runs. Runs 3 and 4 failed on the fresh node before
anything was changed; the fresh-node run that passes is run 5.

### Phase 7 — Drill `silent-stop`

`drills/silent-stop/`: `inject` (`systemctl stop rl-backup.timer`, print `inject_at` and the
current metric value as `last_success_at`), `verify` (timer state, metric age, newest object
age), `cleanup` (`systemctl start rl-backup.timer`, wait for the next success, at most 6 min).
`expected.json`: alert `BackupTooOld`, expected detection
`900 s − (inject_at − last_success_at) + 120 s + up to 60 s` (scrape and evaluation).

Originally planned: run 1 before the rule exists (`rule_present: false`, `detected: false`,
a 30-minute window), then the rule, then run 2. As built, the rule `BackupTooOld` (D14) in
`deploy/alerts/rules.yaml`, its cases in `tests/alerts/alerts.test.yaml` and
`runbooks/backup-too-old.md` were merged with Phase 5, before any run, and the owner decided
(2026-12-17, risk 19, option b) to keep them: **both runs have the rule.**

Runs 1 and 2: the same drill; record `pending_at`, `firing_at` (from Prometheus `ALERTS`),
`detection_seconds` from inject and from the last success; `cleanup`; the alert resolves.
What the owner would have noticed without the rule comes from the alert polls before the
alert fires (nothing else reacts) and the `backup` profile; the README states that the run
without the rule was not made.

**Checkpoint:** `results/` holds two `detected: true` records for `silent-stop`, both within
960 to 1020 s of the last success; the rule, its tests and both runbooks are in `main`; no
alert firing after `cleanup`; the rule stays inactive on a healthy node for a whole session.

### Phase 8 — Documentation, audit, acceptance

- `runbooks/restore-db.md`: when to use; what you need (a session, `project44-rl-operator`,
  the time of the damage as `Before`); the commands (`rl-drill restore-db restore` with
  `Before`, then `verify`); how to read the output; what "verified" means; if the checksum is
  not what you expect, stop and pick an earlier `Before`, do not re-run blindly; the
  `pre-restore` copy; expected RTO and RPO.
- `runbooks/backup-too-old.md`: `backup` profile first (timer state, journal, newest object
  age); then the textfile mount and `node_textfile_scrape_error`; `AccessDenied` in the
  journal; postgres pod not Ready; disk space; fix; confirm the metric moves and the alert
  resolves. Lists `silent-stop` under "Known causes".
- `docs/adr/0004-node-level-backup.md`: context (hop limit 1, no AWS credentials in pods);
  options (hop limit 2: every pod gets the node's credentials; static keys in a Secret: keys
  in the cluster and in someone's hands; a CronJob with EKS Pod Identity or IRSA: the
  production answer, not available on k3s); decision (systemd timer on the node,
  `kubectl exec`); consequences (one node is one point of backup; the backup depends on the
  node's kubeconfig; metrics through the textfile collector; restores go through SSM; the
  app connects as the image's superuser `app`, a least-privilege role is out of scope).
- `README.md` "Disaster recovery": definitions, targets (D16), the table of the three
  `restore-db` runs and two `silent-stop` runs generated by `tools/results_table.py`, the
  worst-case RPO, links to the runbooks and the ADR.
- `.github/workflows/backup-audit.yml`: weekly and `workflow_dispatch`, job
  `if: github.ref == 'refs/heads/main'`, role `project44-gha-audit` (`AUDIT_ROLE_ARN`),
  `permissions: contents: read, id-token: write`, `mask-aws-account-id: true`, bucket name
  only from the secret and masked with `::add-mask::`, no `set -x`. Every check runs with
  `--query` and compares inside the script; the log shows only one `pass: <check>` or `FAIL: <check>` line per check, never
  a policy, a diff or raw CLI output. Fails if a current object under `postgres/` is older than 7 days + 24 h
  (S3 may delay expiration) or if a setting from D5–D6 differs. The job summary holds the same
  pass/fail lines only (no counts or ages): no bucket name, keys, ARNs or policy text.
- Security agent on the whole tree and the GitHub settings; the acceptance list (section 10);
  the understanding check (section 11).

**Checkpoint:** acceptance list green; `backup-audit.yml` green on a manual run.

---

## 8. Results record

One file per run: `results/<UTC yyyymmddTHHMMSSZ>-<drill>-run<N>.json`, written by
`tools/drill.py` from redacted data only; times ISO 8601 UTC from the node's clock.

```json
{
  "drill": "restore-db",
  "run": 3,
  "fresh_node": true,
  "instance_changed": true,
  "backup_key": "postgres/app/app-20270110T175932Z.sql.gz",
  "backup_at": "2027-01-10T17:59:32Z",
  "rows_at_backup": 60,
  "checksum_at_backup": "9f…",
  "late_rows": 5,
  "rows_before": 65,
  "disaster_at": "2027-01-10T18:02:11Z",
  "restore_started_at": "…",
  "verified_at": "…",
  "rows_after": 60,
  "checksum_after": "9f…",
  "rows_lost": 5,
  "approval_wait_seconds": 95,
  "rpo_seconds": 159,
  "rto_seconds": 1201,
  "verdict": "pass",
  "notes": "node start and Flux 6m40s of the RTO"
}
```

`silent-stop` records: `run`, `rule_present`, `inject_at`, `last_success_at`, `detected`,
`pending_at`, `firing_at`, `detection_seconds_from_inject`,
`detection_seconds_from_last_success`, `observation_window_seconds`, `recovered_at`,
`resolved_at`, `verdict`.

---

## 9. GitHub Actions

| Workflow | Change |
|---|---|
| `gitops.yml` | namespace `db`, random `postgres-auth`, postgres Ready, `/items` round trip, NetworkPolicy check; shellcheck and forbidden commands cover the new node and drill scripts |
| `verify-digest.yml` | `deploy/db`: only `docker.io/library/postgres` by digest |
| `monitoring.yml` | promtool tests for `BackupTooOld` |
| `app.yml` | unchanged (new digest through the usual bump PR) |
| `drills.yml` (from Brief 3) | `expected.json` of the two new drills; redaction patterns over `results/` |
| `monitoring.yml`, `drills.yml` (Brief 3; no `docs.yml` exists) | `monitoring.yml` already requires a file for every `runbook_url`; `drills.yml` runs `tools/results_table.py --check`, which since Phase 8 also checks the README DR table against `results/` |
| `backup-audit.yml` | new (Phase 8): role `project44-gha-audit`, main only, pass/fail lines only |
| `infra.yml`, `session.yml`, `reaper.yml` | unchanged; they never touch the cluster or the bucket |

---

## 10. Acceptance checklist (from the brief)

This is the list as planned, so its boxes stay empty. What was checked, when, and the
evidence are in [docs/acceptance-brief4.md](docs/acceptance-brief4.md).

- [ ] Three `restore-db` runs with RTO and RPO in `results/`; one has `fresh_node: true`.
- [ ] `silent-stop` has two records with the rule, both detected (the brief asked for one
      `detected: false` run before the rule; not made, see risk 19).
- [ ] `BackupTooOld` in `deploy/alerts/rules.yaml`, `runbooks/restore-db.md` and
      `runbooks/backup-too-old.md` are in `main`.
- [ ] `aws s3api list-objects-v2` on the bucket (as `claude-ro`) shows no current object with
      `LastModified` older than 7 days, allowing the documented S3 delay; `backup-audit.yml`
      checks the same.
- [ ] No database password in git (`git log -p --all -S POSTGRES_PASSWORD` shows only
      `secretKeyRef` references and documentation; gitleaks with the repository rules over
      the whole history), in the state (`terraform show` of `infra/` and the bootstrap), or
      in workflow logs (no workflow has a kubeconfig; `gitops.yml` never prints its kind
      Secret).

Additional checks
- [ ] `restore` run twice: same checksum, exit 0 both times.
- [ ] `iam simulate-principal-policy` for `project44-node`: `s3:DeleteObject` denied,
      `s3:PutObject` outside `postgres/` denied, nothing on the state bucket.
- [ ] `terraform test` in `infra/bootstrap` passes.
- [ ] After `session.py stop` the backups are still there and the next start restores them
      (run 3; as run, run 5).
- [ ] `BackupTooOld` stays inactive on a healthy node for a whole session, including the
      first 20 minutes after boot.

---

## 11. Understanding check (owner, aloud, in English, no notes)

Answers are deliberately not written here.

1. Define RTO and RPO. Who sets the targets in a company?
2. Why is replication not a backup?
3. What did the first `silent-stop` run teach you about your alerts?
4. Why does the backup run on the node and not in a pod?
5. What would change with a 1-hour RPO target, and with a 1-minute target?

---

## 12. Cost

| Item | Estimate (eu-north-1) | Note |
|---|---|---|
| S3 storage | 288 dumps/day × ≈ 10 KiB × 7 days ≈ 20 MiB | ≈ 0 USD |
| S3 requests | 2 PUT per backup, only while a node runs (≈ 50/day at 2 h) | ≈ 0.01 USD/month |
| EC2 `m7i-flex.large`, gp3 30 GB, public IPv4 | as Brief 3, ≈ 0.12 USD/h while on | Brief 4 adds no instance |
| Drill time | run 3 and both `silent-stop` runs ≈ 2 h extra | ≈ 0.25 USD |

The bucket is the only persistent resource and holds at most seven days of small files. The
Free plan credit is the real budget.

---

## 13. Risks and known pitfalls

| # | Risk | Mitigation |
|---|---|---|
| 1 | Brief 3 Phases 5–6 slip, so the drill tooling does not exist. | Phase 1 waits for Brief 3 Phase 6; if it ends early, Phase 6 here builds `drill.py` / `redact.py` first (section 2). |
| 2 | Pods cannot reach IMDS (hop limit 1). | Intended; the backup runs on the node (ADR 0004). Production: EKS Pod Identity. |
| 3 | The local volume is lost with every session. | Intended; S3 is the durable copy; run 3 proves it. |
| 4 | A fresh node backs up its empty database, and those dumps are the newest. | `restore.sh --before` ignores them; keys are never overwritten, so the old dumps stay until the lifecycle expires them. |
| 5 | The timer fires during a restore and uploads a half-restored database. | D17: timer stopped, running backup awaited, timer restarted on exit; `--single-transaction`. |
| 6 | A restore run by mistake drops good data. | `--yes` required, `--before` required, pre-restore copy in S3, only `project44-rl-operator` can run it. |
| 7 | A compromised node overwrites or back-dates backups, so the lifecycle removes the good data or a restore runs its SQL as superuser. | D5 (2) create-only writes; deletes and configuration changes denied; `restore.sh` skips back-dated keys (D17). A node that can add objects can still add a newer, malicious dump: that is why a restore always takes `--before` the time of the damage, and the owner reads the output before trusting it. |
| 8 | A dump of a missing database "succeeds" with an empty file. | `pg_dump` fails on a missing database (`pipefail`); a dump without `gzip -t` passing and pg_dump's completion line is refused (tested with stubs: empty, cut, failing). |
| 9 | Reporting an RPO of zero. | D15 measures from the dump start in the key; run 2 is late in the interval; late rows make the loss visible; README states the worst case. |
| 10 | Versioned bucket keeps expired data as noncurrent versions. | D6; no overwrites; the check uses current versions. |
| 11 | `absent()` fires on every fresh node before the first backup. | D14 boot guard; promtool test; checked for a whole session. |
| 12 | Textfile collector sees nothing. | The mount exists since Brief 3; `absent()` and `node_textfile_scrape_error` in the runbook. |
| 13 | Password leaks through `ps`, cloud-init log, SSM output or a workflow log. | D11: file-based `create secret`, `umask 077`, trap removal, no `set -x`; scripts never read it; no workflow has a kubeconfig; gitleaks rules for PostgreSQL URLs and literal passwords. |
| 14 | `restricted` Pod Security rejects the postgres image, or `PGDATA` moved in 18. | Explicit user 999, emptyDirs; check the image's `PGDATA` when pinning; kind test in `gitops.yml`. |
| 15 | systemd hardening breaks `k3s kubectl` on the node. | Test each option on a session; drop one only with a comment. |
| 16 | S3 expiration lags a day or two. | The audit tolerates 24 h. |
| 17 | Free plan credit runs out. | Sessions of two hours; drills batched; the credit checked before Phase 1. |
| 18 | Two projects' resources collide in one account. | Every name carries `project44` (roles, documents, bucket, node); `rl-*` names of other projects are left alone. |
| 19 | `silent-stop` run 1 was to run before the rule `BackupTooOld` exists, but the rule was merged with Phase 5 (it shares `rules.yaml` with the other alerts, and `rules`, the promtool tests and the `flux` smoke check require it). | **Decided 2026-12-17 by the owner: option (b).** Both runs have the rule; the README, the drill's README, `expected.json` and the acceptance list say that the run without the rule was not made, and what stands in for it (the alert polls before the alert fires). Rejected: (a) parking the rule with two pull requests, which would have changed the rule, its tests, the `flux` smoke check and the runbook list twice. |

---

## 14. Out of scope

From the brief: high availability of the database, point-in-time recovery, the agent. Also:
a customer-managed key, S3 Object Lock, cross-region copies, restore automation in CI, a
least-privilege database role for the app, a second node.

---

## Sources

- project43/PLAN.md and the project43 tree at `main` and PR 7 (2026-12-16).
- S3 lifecycle in versioned buckets (expiration adds a delete marker, noncurrent versions
  need their own action, lone delete markers need `ExpiredObjectDeleteMarker`):
  https://docs.aws.amazon.com/AmazonS3/latest/userguide/lifecycle-expire-general-considerations.html
  and https://docs.aws.amazon.com/AmazonS3/latest/API/API_LifecycleRule.html
- AWS Free Tier terms: https://aws.amazon.com/free/terms
- AWS-managed SCPs in new accounts (region limits):
  https://docs.aws.amazon.com/accounts/latest/reference/scps-and-rcps-for-projects.html
- Textfile collector: the Unix time as the value, alert on `time() - metric`:
  https://oneuptime.com/blog/post/2026-07-31-monitor-daily-metric-jobs/view
