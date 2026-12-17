# ADR 0004: The backup runs on the node (systemd timer), not in a pod

- Status: Proposed
- Date: 2026-12-17 (proposed, written in Phase 8 before the drills ran); to be accepted
  when the three `restore-db` runs in `results/` have passed

## Context

PostgreSQL runs in the k3s cluster (namespace `db`, `postgres-0`, a 2 Gi `local-path`
volume). The node is new at every session (`user_data_replace_on_change`), so the volume
is lost at every `session.py stop`: S3 is the only copy that survives. The brief asks for a
backup every 5 minutes, a restore by script, and a measured RTO and RPO.

Something has to get a dump out of the database and into S3, and it needs AWS credentials
for that. The constraints:

- The node's instance metadata allows IMDSv2 with hop limit 1, so pods cannot reach it and
  get no AWS credentials. That is deliberate (Brief 3, `infra/`): a compromised pod must not
  inherit the node's role.
- CI roles never get write access to the cluster or the bucket; AWS access in CI is OIDC
  only, and nothing in the repository holds an access key.
- The repository is public and the dumps hold application data.
- The only AWS credential on the node is the instance profile, which is already there.

Options considered:

1. A CronJob in the cluster that runs `pg_dump` and uploads, with credentials from EKS Pod
   Identity or IRSA.
2. A CronJob with the credentials another way: hop limit 2 (every pod on the node can then
   use the node's role), or static access keys in a Secret.
3. WAL archiving (`archive_command`, pgBackRest or similar) from the PostgreSQL pod.
4. EBS snapshots of the volume.
5. A managed database (RDS) with its own backups.
6. A systemd timer on the node that runs `pg_dump` inside the pod with `kubectl exec` and
   uploads with the instance profile.

## Decision

Option 6 (PLAN.md D3-D9, D12-D13, D16).

- `node/systemd/rl-backup.timer` starts `rl-backup.service` (`Type=oneshot`) 4 minutes
  after boot and then 5 minutes after each start. The service runs `/opt/rl/node/rl-backup.sh`,
  installed from the session's commit like the rest of `/opt/rl`.
- The script runs
  `k3s kubectl -n db exec postgres-0 -c postgres -- pg_dump --no-password --format=plain --no-owner --no-privileges app | gzip -9`,
  refuses a dump that fails `gzip -t` or lacks pg_dump's completion line, writes a
  `.sha256`, and uploads both with `aws s3api put-object --if-none-match '*'` to
  `postgres/app/app-<UTC time>.sql.gz` (the key holds the dump's start time, which is what
  the RPO is measured from). No file with a fixed name such as `latest` is ever written.
- `pg_dump` runs inside the pod over its local socket, so the backup never reads the
  database password and the pod needs no AWS access. The bucket is derived from
  `aws sts get-caller-identity` on the node, so no name or account ID is in git.
- The node role may put, get and list under `postgres/` and may delete nothing. The bucket
  policy (`infra/bootstrap/backup.tf`, applied by the owner) makes writes create-only
  (an overwrite would make the old dump a noncurrent version, which the lifecycle deletes
  after a day), lets only the node and the owner read dumps, and lets only the owner delete
  or change the bucket's protection. Versions expire after 7 days. The weekly
  `backup-audit.yml` checks these settings with a read-only role that can list keys but never
  read a dump.
- On success the script writes `rl_backup_last_success_timestamp_seconds` (and size and
  duration) through the node-exporter textfile collector. Only a success updates it, so the
  alert `BackupTooOld` measures the age of the last good backup.
- `restore.sh` runs on the node as well, shares the backup's lock, and is described in the
  README section "Disaster recovery".

Rejected:

1. **CronJob with Pod Identity or IRSA.** This is the production answer, and it is not
   available here. EKS Pod Identity needs the EKS agent. IRSA needs the cluster's
   service-account issuer to be published and registered as an IAM OIDC provider, which on
   a self-managed k3s node that is rebuilt every session means new signing keys and a
   public discovery document each time. Without one of them a pod can reach AWS only
   through the next option.
2. **Hop limit 2 or static keys.** With hop limit 2 every pod on the node, including a
   compromised one, can use the node's role. Static keys in a Secret are keys in the cluster
   and in someone's hands, and the repository's rule is no AWS credential outside the
   instance profile and OIDC.
3. **WAL archiving or pgBackRest.** It would give point-in-time recovery and an RPO of
   seconds, but the brief leaves PITR out of scope (PLAN.md section 14). It also has the
   same credential problem as option 1, because the archiving command runs inside the
   PostgreSQL pod. Honest cost: a restore to an exact second is not possible here.
4. **EBS snapshots.** The volume is replaced with every node, so a snapshot schedule would
   need its own rights and lifecycle, restoring means attaching a volume to a new node, and
   a snapshot of a running database is crash-consistent, not a checked dump. A logical dump
   can be loaded into a new database and verified before the old one is dropped.
5. **RDS.** It would remove the problem, and also the exercise: the brief is a database in
   k3s with a restore script whose result is measured.

## Evidence

Nothing about this decision has been measured yet. At the time of writing:

- `terraform test` in `infra/bootstrap` passes against mocked providers (PLAN.md status,
  2026-12-16); nothing is applied. The tests check the bucket settings, the policy
  statements, the lifecycle and the node and audit policies.
- `rl-backup.sh` passes stub tests in WSL (empty, cut and failing dumps are refused).
- `restore.sh` has not been run. The owner reads it line by line before the first run.
- No `restore-db` or `silent-stop` run exists. The results go to `results/`; the README
  section "Disaster recovery" shows them as `not measured yet` until they do.
- Not yet checked: `iam simulate-principal-policy` for the node role (`s3:DeleteObject`
  denied, `s3:PutObject` outside `postgres/` denied), the first backup after boot, and that
  the backups of one session are restored on the next (run 3).

## Consequences

- One node is one point of backup. If the node dies between two timer runs, the data since
  the last dump is gone, and the backup depends on that node's k3s and `kubectl`.
- The alert rides on the same node. Prometheus and the textfile collector run in the cluster
  they watch, so a dead node produces no `BackupTooOld`. The weekly audit checks the bucket's
  settings and the age of objects, not that a backup happened recently. A watchdog outside
  the node is not part of this brief.
- What the 5-minute RPO gives: every restore loses at most the rows written after the dump
  that was restored, which is at most the interval plus the dump's duration (D16). The drills
  make that visible as rows (`rows_lost`), not only as a number of seconds.
- What it does not give: a restore to any other moment than a dump's start; any backup in
  the first minutes of a fresh node (the timer starts 4 minutes after boot); any backup while
  no session runs (there is no node and no data then); protection from a compromised node
  that adds a newer, malicious dump (the bucket refuses overwrites and deletes, so old dumps
  stay, which is why a restore always takes `--before` the time of the damage and the owner
  reads its output).
- The backup is a logical dump of one database (`app`) without owners and privileges. It
  is protected in S3 by SSE-S3 only; a customer-managed key is out of scope.
- The app connects as the image's superuser `app`; a least-privilege database role is out of
  scope (accepted by the owner, 2026-12-17). The service runs only constant, parameterised
  SQL, and the pod has no service account token, no metadata access and a restricted
  profile, but whoever broke the service would get a superuser and `COPY ... PROGRAM` in the
  database pod. A second role would also need its grants repeated after every restore, since
  a restore creates a new database without privileges. Production gives the service its own
  role and keeps the superuser for maintenance.
- NetworkPolicy limits only ingress to PostgreSQL (namespace `app`, port 5432). There is no
  egress policy in `db` or `app`, so a compromised pod could still connect outwards.
- Metrics go through the textfile collector, and restores go through the SSM documents
  of ADR 0003, so a new drill step is a pull request and a bootstrap apply.
- What production would do: EKS with Pod Identity so a CronJob or the database operator gets
  short-lived credentials without touching the node, and RDS or a PostgreSQL operator with
  WAL archiving to S3 for point-in-time recovery and an RPO of seconds, plus cross-region or
  cross-account copies and a restore test on a schedule. Revisit this decision if the
  cluster moves to EKS, if the RPO target drops below the dump interval, or if more than one
  database or node has to be backed up.
