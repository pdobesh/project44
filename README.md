# project44 — Restore drill

Brief 4: PostgreSQL in k3s, backups to S3 every 5 minutes, and a scripted restore with
measured RTO and RPO. The results are in [Disaster recovery](#disaster-recovery), the plan
and its status in [PLAN.md](PLAN.md), and the acceptance list with its evidence in
[docs/acceptance-brief4.md](docs/acceptance-brief4.md).

This repository started as a copy of
[pdobesh/project43](https://github.com/pdobesh/project43) (Brief 3, "Drill lab") at commit
`64af9ec`, with a fresh history: the node, Flux, monitoring, the alerts and the alert drills
come from there. [docs/learning-log.md](docs/learning-log.md) keeps Brief 3's entries and
[docs/acceptance.md](docs/acceptance.md) is Brief 2's acceptance record; both refer to
project42 and project43 on purpose.

A small Python service delivered to k3s on AWS by Flux. The image is deployed by
digest and carries an SBOM and build provenance. A rollback is `git revert`.

| Path | What |
|---|---|
| `app/` | Service (`/health`, `/metrics`, `/work`, `/items` on PostgreSQL, drill hooks), pytest, Dockerfile |
| `infra/bootstrap/` | One-time, by the owner: S3 buckets for the state and the backups, IAM roles for CI (GitHub OIDC), the node and the operator, the two SSM documents, network (VPC, subnet, security group), budget alert |
| `infra/` | EC2 node with k3s and Flux in `user_data`, applied by `infra.yml` |
| `deploy/` | kustomize for the app and `loadgen` (`app/`), PostgreSQL (`db/`), namespaces (`namespaces/`), admission policies and Flux's identities (`policy/`), Flux (`flux-system/`), monitoring (`monitoring/`), alert rules and scrape monitors (`alerts/`) |
| `node/` | Scripts that run on the node: the backup and its systemd timer, the restore, the entry points for drills and evidence |
| `drills/` | One directory per drill: its steps, `expected.json` and a README |
| `tools/` | For the owner and CI: sessions, the drill runner, redaction, the results tables, the digest bump |
| `results/` | Drill records and their redacted evidence |
| `runbooks/` | One runbook per alert, linked from its `runbook_url`, and [restore-db](runbooks/restore-db.md) |
| `docs/` | Acceptance records, ADRs, the learning log, the understanding check |
| `tests/alerts/` | promtool unit tests for the alert rules |
| `.github/workflows/` | App pipeline, digest verification, Terraform plan and apply, sessions and the nightly reaper, checks in kind, alert rules, drill records, backup audit, secrets scan |

## The service

```powershell
cd app
python -m venv ..\.venv
..\.venv\Scripts\pip install --require-hashes -r requirements.txt
..\.venv\Scripts\pip install -r requirements-dev.txt
..\.venv\Scripts\python -m pytest
```

| Env var | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Listen port |
| `APP_VERSION` | `dev` | Shown by `/health` and `app_info`; set to the git SHA at build time |
| `DRILL_HOOKS` | `off` | Exactly `on` enables `/debug/alloc` and the health flag file; `deploy/app` sets `on` for the `oom-kill` drill (`ci-smoke.sh` checks the hooks are bounded) |
| `HEALTH_FAIL_FILE` | `/tmp/health-fail` | If it exists (and hooks are on), `/health` returns 503 |

The container runs as UID 10001 and needs only `/tmp` writable (an `emptyDir` in Kubernetes).

## Bootstrap (owner, once)

Prerequisites: an AWS account, admin credentials in your local shell, a **public**
GitHub repository for this code.

**First**, in GitHub: *Settings → Environments*:
- `infra`: **required reviewers** yourself; **deployment branches** only `main`.
- `cleanup`: no reviewers (the nightly reaper runs unattended); only `main`.

Only jobs in those environments can assume the apply and cleanup roles, so these settings
protect AWS write access. Create them before the steps below: the role ARNs are stored
in them, and a job that names a missing environment would create it unprotected.
(For project44 the owner creates both in Phase 1, before the first bootstrap apply.)

The bootstrap does not create the GitHub OIDC provider (`create_oidc_provider = false`):
projekt41 owns it in this account. Nor does it manage the account's IMDS defaults
(`manage_instance_metadata_defaults = false`): project42's bootstrap does.

```powershell
cd infra\bootstrap
copy terraform.tfvars.example terraform.tfvars   # fill in owner, repo, their IDs, e-mail
terraform init
terraform apply
terraform output -raw gh_commands                # run the printed gh commands
terraform output -raw gh_commands_backup         # and these two, for the backup audit
```

The printed commands store the role ARNs and the two bucket names as **secrets**
(they contain the AWS account ID, and Actions logs of a public repository are public:
secrets are masked there), the rest as variables, and finally `AWS_ENABLED=true`,
which turns on the plan and apply jobs. The apply role ARN is a secret of the
environment `infra`, the cleanup role ARN one of `cleanup`, so only jobs in that
environment can read it.

Dependabot pull requests get no secrets, so they stop at `validate`. To see the plan of
a provider update before merging, push an empty commit to its branch
(`git commit --allow-empty -m "run plan"`): the run then belongs to you.

The apply role cannot write IAM or the network; it may launch
only an allowed instance type from an Amazon AMI into the project subnet, and change or
terminate only instances tagged `Project=project44`; the instance must use shared
tenancy and IMDSv2, the root volume encrypted gp3 of at most 30 GB. Neither CI role
has `ReadOnlyAccess`: they read only enumerated EC2 descriptions, attributes (user
data) of the project's own node, the public AMI parameter, the node role and the state,
so a pull request cannot read data in the account. The apply role cannot change the
metadata options of a running node and launches only with IMDSv2 and hop limit 1.
The node role allows Session Manager (no SSM parameters) and, in the backup bucket, put,
get and list under `postgres/` with an explicit deny on deletes. Nothing else: it has no
access to the state bucket.

The roles trust GitHub's immutable OIDC subject
(`repo:owner@<owner id>/repo@<repo id>:...`, see
`gh api repos/<owner>/<repo>/actions/oidc/customization/sub`). A renamed account or
repository keeps working; a new one with a freed name does not match. The plan role
trusts only pull requests, the apply role only the environment `infra`, the cleanup role
only `cleanup`. The cleanup role reads like the plan role, writes the state and can
terminate only instances tagged `Project=project44`; explicit denies stop it from
creating, starting or changing anything.

The environment approval comes before the apply job makes its plan: what you review is
the plan of the pull request. The apply summary lists what was actually planned.

## The node (`infra/`)

One `m7i-flex.large` (2 vCPU, 8 GiB, 30 GB gp3) with Amazon Linux 2023 and k3s, launched
into the subnet and security group from the bootstrap, and only while a session runs. Nothing listens to the internet: the security group has no
ingress rules, Traefik and the service load
balancer are disabled, the Kubernetes API is not exposed. Flux and image pulls are
outbound only. Shell access is SSM Session Manager (`terraform output ssm_session`).
IMDSv2 with hop limit 1 keeps pods away from the node's AWS credentials.

On and off (`node_enabled`, default `false`):

| What | How |
|---|---|
| Start | `python tools/session.py start`: runs `session.yml` with `start` (you approve it in `infra`), then waits until the node runs and its SSM agent is online |
| Stop | `python tools/session.py stop` |
| State | `python tools/session.py status` (read-only AWS calls) |
| Nightly | `reaper.yml` at 23:00 UTC applies `node_enabled=false` with the cleanup role |

Every start is a fresh node at the commit of the run: `user_data` installs Flux from that
commit (`git_commit`, a full SHA from `github.sha`, never an input), then Flux syncs
`main`. `infra.yml`, `session.yml` and `reaper.yml` share one concurrency group, so two
Terraform runs never race.

`.github/workflows/infra.yml`: `validate` on every change, `plan` on pull requests
(read-only role), `apply` on `main` in the environment `infra` after your approval.
That apply leaves the node off, so merging a change to `infra/` ends a running session.

k3s is pinned (`k3s_version`) and both the binary and `install.sh` are checked
against SHA256 in `user_data`. To upgrade, update the four `k3s_*` variables together.
The node also installs OS updates on first boot, sets `protect-kernel-defaults`,
enforces Pod Security `baseline` in namespaces without their own label (warns on
`restricted`) and writes an API audit log (metadata only). SELinux stays permissive:
the k3s SELinux policy would come from an unpinned package repository.

The node is replaced, not changed in place: a change to `user_data`, the root volume,
the security group or the default tags takes effect at the next `session.py start`
(the apply role may not modify volumes, network interfaces or tags of a running node).

## Flux (`deploy/flux-system/`)

`gotk-components.yaml` is the unmodified `flux install --export` of Flux v2.10.2
(source, kustomize and helm controllers, network policies on); the kustomization pins
the three controller images by digest. `gotk-sync.yaml` holds what Flux syncs: this public
repository over HTTPS, branch `main`, every minute, with six Kustomizations (prune and
wait): `flux-system` (Flux itself), `policy` (admission policies: images by digest
only, Services `ClusterIP` only; namespaces `app`, `db`,
`monitoring` and `monitoring-node` with their labels from `deploy/namespaces/`, the
identities `app-reconciler`, `db-reconciler` and `monitoring-reconciler`), `app`, `db` and
`monitoring`, which wait for `policy`, and `alerts`, which waits for `monitoring`.
`monitoring` and `alerts` are applied as `monitoring-reconciler`, which may manage only
HelmReleases, OCIRepositories, alert rules and scrape monitors in namespace `monitoring`.
What the chart installs is applied by helm-controller as cluster-admin; the limit there is
`verify-digest`, which checks the chart, its values and the host mounts.
`db` is applied as `db-reconciler`, which may manage only StatefulSets, Services and
NetworkPolicies in namespace `db`, and no Secret. `app` is applied as `app-reconciler`,
which may manage only Deployments and Services in namespace `app`: a change under
`deploy/app/` cannot create RBAC, cluster-wide objects or pods elsewhere, nor drop the
namespace's Pod Security or digest-only labels. `flux-system` enforces Pod Security
`restricted` and digest-only images too. There is no `flux bootstrap` and no deploy key:
Flux only reads a public repository.

`verify-digest` renders all six trees: `deploy/app` may run only this repository's
attested image, `deploy/db` only the official `postgres` image by digest and no Secret,
`deploy/policy` and `deploy/alerts` no workloads, `deploy/flux-system` only the Flux
controllers from `ghcr.io/fluxcd`, `deploy/monitoring` the chart and every image in
its values by digest.

On first boot the node downloads the commit of the session run and runs
`tools/flux-install.sh`; from then on the cluster follows `main`, so a new node converges
with no manual `kubectl`. The `gitops` workflow runs the same script in kind on every pull
request, points Flux at the commit under test, and checks that the policy, the app,
PostgreSQL, monitoring and the alerts come up from git, with the image digest from git. Not
in git are the Secrets for Grafana and PostgreSQL: `user_data` creates them on the node, the
job creates its own.

To upgrade Flux: export again with the new CLI (verify its checksum), update the three
image digests, open a pull request.

## Monitoring (`deploy/monitoring/`)

`kube-prometheus-stack` 96.2.2 (Prometheus, Alertmanager, Grafana, the Prometheus
operator, kube-state-metrics, node-exporter), installed by Flux's helm-controller from a
`HelmRelease`. The chart comes from `oci://ghcr.io/prometheus-community/charts` through
an `OCIRepository` pinned by digest, and every image in the values is pinned by digest:
the namespaces are selected by the digest-only policy, so an unpinned image is rejected.

| Namespace | Runs | Pod Security |
|---|---|---|
| `monitoring` | Prometheus (2 days, at most 3 GB, 5 Gi local-path volume), Alertmanager, Grafana, operator, kube-state-metrics | `restricted` |
| `monitoring-node` | node-exporter only (hostNetwork, hostPID, host filesystem read-only) | `privileged` |

- k3s runs etcd, the scheduler, the controller manager and kube-proxy inside its own
  binary, so those targets and their alerts are off. The default `TargetDown` alert is
  off too; `deploy/alerts` replaces it (see Alerts below).
- Alertmanager has no receiver (PLAN.md, O1), so nobody is notified. Alerts are read from
  Prometheus (the evidence profile `alerts`) or in Grafana.
- node-exporter's textfile collector reads `*.prom` files from
  `/var/lib/node_exporter/textfile` on the node (created by `user_data`, root only),
  mounted read-only at `/host/textfile`.
- Nothing is exposed: every Service is `ClusterIP`, the security group has no ingress
  rule (node-exporter's port 9100 on the node's own network is not reachable).
- Grafana's admin password is random, created on the node by `user_data` with
  `openssl rand` into the Secret `monitoring/grafana-admin`: never in git, `user_data`
  or a log. Grafana's RBAC is namespaced and its sidecars watch `monitoring` only.
- kube-state-metrics runs without the `secrets` and `configmaps` collectors, so its
  ClusterRole cannot read Secret or ConfigMap data.

Access through Session Manager (owner, on the node):

```bash
sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
sudo k3s kubectl -n monitoring port-forward svc/kps-grafana 3000:80
```

To reach it from the laptop, forward a port through SSM
(`AWS-StartPortForwardingSession` to the node's port 3000 while the port-forward runs).

The `gitops` job checks in kind: HelmRelease Ready, all pods Ready and running by
digest, only `ClusterIP` Services, host access only in `monitoring-node`, Grafana's
password from the Secret and no Grafana ClusterRole, kube-state-metrics without access
to Secrets, the limits of `monitoring-reconciler`, every scrape target `up`, and a test
file in the textfile directory exported as a metric. `verify-digest` allows only an
`OCIRepository` from prometheus-community and the `HelmRelease` that uses it, with
read-only host mounts.

To upgrade: new chart tag and digest in `source.yaml`, then the image tags and digests
in `release.yaml` (render the chart with `helm template` and resolve each tag).

## Alerts (`deploy/alerts/`) and runbooks (`runbooks/`)

This project's alerts, applied by the Flux Kustomization `alerts` once `monitoring` is
Ready (their kinds are CRDs from the chart), as `monitoring-reconciler`:

| Alert | Fires when (for 1 minute) | Severity | Runbook |
|---|---|---|---|
| `AppHighErrorRate` | over 5 % of `loadgen`'s requests in the last minute without a 2xx answer | critical | [app-high-error-rate](runbooks/app-high-error-rate.md) |
| `AppPodRestarting` | an `app` container restarted in the last 5 minutes | warning | [app-pod-restarting](runbooks/app-pod-restarting.md) |
| `BackupTooOld` | the newest successful database backup is older than 15 minutes, or none was recorded 20 minutes after boot | warning | [backup-too-old](runbooks/backup-too-old.md) |
| `DrillFilesystemAlmostFull` | `/var/lib/rl-drill` has under 10 % free | warning | [drill-filesystem-almost-full](runbooks/drill-filesystem-almost-full.md) |
| `TargetDown` | a scrape target of a job is down | warning | [target-down](runbooks/target-down.md) |

- Traffic comes from `loadgen` (`deploy/app/loadgen.yaml`): the app image, by the same
  digest, running a short Python loop that calls `app:80/work` twice a second and
  counts the results in `loadgen_requests_total{code}` (`"error"` when no answer
  arrives). The error rate is measured from the client's side.
- Prometheus scrapes the app through its Service (`ServiceMonitor`, so a Service that
  points at the wrong port shows as a target that is down) and `loadgen`'s pods
  (`PodMonitor`).
- Latency (`http_request_duration_seconds`) and traffic are on dashboards, not alerted.
- The `monitoring` workflow (job `rules`) checks the content of `deploy/alerts`: only
  these three kinds in `monitoring`, monitors for namespace `app` without credentials or
  TLS settings, every alert with `for: 1m`, a severity, a
  summary, a description and a `runbook_url` to an existing runbook; then
  `promtool check rules` and `promtool test rules` with
  [`tests/alerts/`](tests/alerts/alerts.test.yaml): each alert fires exactly one minute
  after its condition starts, not before, and similar series that must not alert do not.
- `gitops` checks in kind: the rules are loaded and healthy, the `app` and `loadgen`
  targets are up, `loadgen`'s successful requests reach Prometheus, and none of these
  alerts fires on a healthy cluster (`BackupTooOld` is not part of that check: kind has no backups).

## Drills over SSM (`node/`, `drills/`)

Two SSM Command documents, created by the bootstrap, run fixed scripts on the node as
root. Nothing takes free-form input:

| Document | Parameters | Runs |
|---|---|---|
| `project44-rl-drill` | `Drill` ∈ disk-full, oom-kill, bad-release, restore-db, silent-stop; `Step` ∈ prepare, inject, restore, verify, cleanup (`prepare` and `restore` for restore-db only); `Before` = `none` or a UTC time, read by restore-db `restore` only | `/opt/rl/node/drill.sh` → `drills/<drill>/<step>.sh` |
| `project44-rl-evidence` | `Profile` ∈ cluster, pod, node, alerts, changes, backup; `Pod` a DNS-1123 name, not starting with `-` (default `none`) | `/opt/rl/node/evidence.sh` |

- The scripts come from the commit the session started at: user_data installs `node/`
  and `drills/` into `/opt/rl` (root only). A changed script needs a new session.
- Output is JSON lines with UTC timestamps, about 4,000 characters per run at most
  (SSM returns it inline). No profile reads Secrets, the environment or the k3s
  configuration.
- The owner runs them with the role `project44-rl-operator` (bootstrap output
  `operator_aws_config`): only these two documents, only on the project's node. The CI
  roles have no SSM rights.

By hand, from the owner's WSL (`tools/drill.py` below does this for you):

```bash
P=project44-rl-operator
id=$(aws ec2 describe-instances --profile $P \
  --filters Name=tag:Project,Values=project44 Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
cmd=$(aws ssm send-command --profile $P --instance-ids "$id" \
  --document-name project44-rl-evidence --parameters Profile=cluster,Pod=none \
  --query Command.CommandId --output text)
sleep 5
aws ssm get-command-invocation --profile $P --command-id "$cmd" --instance-id "$id" \
  --query StandardOutputContent --output text
```

The drills (`disk-full`, `oom-kill`, `bad-release`) and what each step prints are in
[drills/README.md](drills/README.md); each drill's README holds its hypothesis. The
`flux` check runs all three in kind on every pull request: `oom-kill` and
`bad-release` must fire their alerts within the maximum in `expected.json`, and
`verify` must report a healthy cluster after every `cleanup`.

## Running a drill (owner)

`tools/drill.py` (standard library and the AWS CLI, profile `project44-rl-operator`)
runs one drill end to end and records it. From WSL, with a session running
(`python3 tools/session.py start`):

```bash
cd /mnt/c/pokusy/project44
python3 tools/drill.py check-denied            # AWS-RunShellScript must be denied
python3 tools/drill.py evidence cluster        # any profile, printed redacted
python3 tools/drill.py run disk-full           # inject, wait for the alert, cleanup, record
python3 tools/results_table.py                 # refresh the table below
```

`run` takes evidence before, injects, polls the alerts every 10 s until every expected
alert fires, cleans up, verifies, waits until the alerts resolve, and takes evidence
after. Alert times come from Prometheus: pending is the alert's `activeAt`, firing is
`activeAt` + the rule's 1 minute, resolved is the end of the firing interval in the
`ALERTS` history. It refuses to start while an expected alert is still active (for
`oom-kill`, about 5.5 minutes after the previous kill).

| Path | In git | What |
|---|---|---|
| `results/raw/<run>/` | no (gitignored) | everything SSM returned, as is |
| `results/evidence/<run>/` | yes | the same files after `tools/redact.py` |
| `results/<run>.json` | yes | times, seconds per interval, within the maxima, health after cleanup; written from the redacted files |

Before committing, read the evidence: `redact.py` masks account IDs, ARNs, access key
IDs, tokens, private keys and secret values, e-mail addresses, instance IDs and public
IPs, and the pre-commit hook and the `drills` workflow refuse anything it would still
mask in `results/`. Also set, in your shell only, the exact values that must never
appear, so they are masked wherever they are:

```bash
export RL_REDACT_LITERALS="<account ID>,<state bucket name>"
```

## Drill results

<!-- results:begin (tools/results_table.py) -->
Seconds: median (min–max). Generated from `results/*.json`; do not edit by hand.

| Drill | Alert | Runs | Inject → firing | Firing → mitigated | Mitigated → resolved | Within max | Healthy after |
|---|---|---|---|---|---|---|---|
| – | – | 0 | – | – | – | – | – |
<!-- results:end -->

## Disaster recovery

Brief 4 puts PostgreSQL in the cluster (namespace `db`, `postgres-0`) and treats the loss of
its data as the failure to rehearse. The node is new at every session, so its volume is
gone at every `session.py stop`: the backups in S3 are the only copy that survives. The
reasoning for backing up from the node and not from a pod is in
[ADR 0004](docs/adr/0004-node-level-backup.md).

### RPO and RTO as measured here

| Term | Meaning in this repository |
|---|---|
| **RPO** (recovery point objective: how much data may be lost) | `T_disaster − T_backup`. `T_backup` is the dump's start time, which is in the key of the backup that was restored. `T_disaster` is the moment the drill drops the database. |
| **RTO** (recovery time objective: how long the service may be down) | `T_verified − T_disaster`. `T_verified` is the first moment the app's `/items/checksum` answers 200 with the checksum of the restored backup. |

Both are computed by `tools/drill.py` from timestamps taken on the node, never by hand. A
run passes only when the restored checksum equals the checksum of the backup that was
written before the disaster, and the rows lost are exactly the "late rows" the drill wrote
after that backup. The loss the RPO allows is therefore visible as rows, not only as seconds.

| Target | Value | Why |
|---|---|---|
| RPO | 5 minutes | The timer interval. Worst case is the interval plus the duration of one dump (1 to 2 s in the drill runs, for a tiny database). |
| RTO, node running | 15 minutes | Restore, then the app answers with the restored data. |
| RTO, fresh node | 30 minutes | Includes node start, Flux, and two owner approvals, which the record states separately. |

The targets were set before any drill ran. Who sets them in a company, and what a
1-hour or a 1-minute target would change, is part of the
[understanding check](docs/understanding-check.md).

### What is backed up, and where

- The database `app`, as a plain SQL dump (`pg_dump`, no owners or privileges, gzipped) with
  a SHA-256 file beside it. Nothing else: not the cluster, not the volume, not the Secrets.
- A systemd timer on the node starts a backup 4 minutes after boot and then every 5
  minutes. The dump is taken inside the PostgreSQL pod and uploaded with the node's
  instance profile; pods have no AWS credentials, and the backup never reads the database
  password. Only a successful run updates the metric that the alert `BackupTooOld` watches.
- Keys are `postgres/app/app-<UTC time>.sql.gz` and `….sha256`, one pair per run. A copy of
  the current database taken before a restore goes under `postgres/pre-restore/`.
- The bucket is created by the owner's bootstrap, so no pull request or CI role can change
  it. Its name contains the account ID, so it is not in the repository: the node derives it
  from its own identity, and the workflows read it only from a secret.
  - Versioning is on, and objects expire after 7 days (noncurrent versions after 1 day).
  - Everything is encrypted with SSE-S3, public access is blocked, ACLs are off, and
    plain-HTTP requests are refused.
  - Writes are create-only: a request that would overwrite a key is refused, because in a
    versioned bucket an overwrite would turn the old dump into a version that the lifecycle
    deletes.
  - Only the node and the owner can read dumps. Only the owner can delete anything or change
    the bucket's protection; the node's role has an explicit deny on deletes.
- [`backup-audit.yml`](.github/workflows/backup-audit.yml) checks these settings every week
  and on demand, on `main` only, with a read-only role that can list keys but never read a
  dump. Its log and summary hold one pass or FAIL line per check, nothing else.

### How a restore works

`node/restore.sh --before <UTC time> [--yes]` restores the newest backup taken before the
given time. There is no default for `--before`: the script never restores "to now", because
on a fresh node the newest dumps are those of an empty database. Without `--yes` it only
prints the backup it would use and exits with code 2. With `--yes` it:

1. stops at once if the backup timer is not installed yet (a fresh node whose bootstrap has
   not finished); otherwise stops the timer and waits for a backup that is running (both scripts take one
   lock); on any exit it releases the lock, starts the timer again if it was running and
   removes its temporary directory;
2. lists only `postgres/app/`, accepts only keys of the expected name, skips a key whose
   upload time is more than 10 minutes away from the time in its name, and stops on a
   listing it cannot parse;
3. downloads the chosen dump and checks its SHA-256 file, the gzip stream and pg_dump's
   completion line before it touches the database;
4. copies the current database to `postgres/pre-restore/` if it exists;
5. loads the dump into a new database `app_restore` in one transaction, then drops `app` and
   renames `app_restore` to `app`, and prints the rows and the checksum.

A failed load changes nothing, and running it twice gives the same database. The commands
for an incident are in [runbooks/restore-db.md](runbooks/restore-db.md); the alert for a
backup that stopped is [runbooks/backup-too-old.md](runbooks/backup-too-old.md).

### How the drills are run

The owner runs both drills from WSL with a session running; the assistant does not.

```bash
cd /mnt/c/pokusy/project44
python3 tools/drill.py restore-db --run 1            # run 2: --run 2; fresh node: --run N --fresh-node
python3 tools/drill.py silent-stop --run 1           # run 2 the same, both with the rule
python3 tools/results_table.py                       # refresh the tables
```

`restore-db` writes rows, waits for the next backup, writes five late rows, drops the
database, restores with `--before` the recorded time, and polls the app until its checksum
matches. `silent-stop` stops the timer and measures how long until `BackupTooOld` fires,
twice. A first run without the rule was planned, to record what is missed without it; the
rule was merged before any run and was not removed again, so that run was not made (PLAN.md
risk 19). Each run's alert polls before the alert fires show the same thing: nothing else
reacts to a stopped timer. The steps, what
each prints and the hypothesis are in [drills/README.md](drills/README.md) and in the
README of each drill under `drills/restore-db/` and `drills/silent-stop/`. Records go to
`results/<UTC time>-<drill>-run<N>.json` after `tools/redact.py`, with their evidence in
`results/evidence/`.

### Results

The table is generated from `results/*.json` by `tools/results_table.py`, and the
`drills` workflow fails if it differs. A run without a record shows `not measured yet`:
there are no numbers here that no drill produced.

<!-- dr-results:begin (tools/results_table.py) -->
Generated from `results/*.json`; do not edit by hand.

**`restore-db`** (seconds)

| Run | Setup | Fresh node | RPO | RTO | Rows lost / late rows | Verdict |
|---|---|---|---|---|---|---|
| 1 | warm node, inject right after prepare | no | 4 | 7 | 5 / 5 | pass |
| 2 | warm node, inject 4 minutes after the backup | no | 255 | 9 | 5 / 5 | pass |
| 3 | fresh node (session stopped and started) | yes | – | – | – / 5 | fail |
| 4 | fresh node again, before the fix was merged (same failure as run 3) | yes | – | – | – / 5 | fail |
| 5 | fresh node after the fix (bootstrap wait) | yes | 7 | 445 | 5 / 5 | pass |

**`silent-stop`** (seconds)

| Run | Setup | Detected | From last success | From inject | Verdict |
|---|---|---|---|---|---|
| 1 | with the rule (a run without it was not made) | yes | 973 | 890 | pass |
| 2 | with the rule, repeated | yes | 976 | 808 | pass |
<!-- dr-results:end -->

What the runs show (2026-12-18 and 2026-12-21):

- Every restore that ran brought back exactly the backup taken before the disaster: the
  checksum matched and the rows lost were exactly the five late rows. All RTOs are well
  inside the targets, because the database is tiny (20 to 40 rows); with real data the
  download and the load would dominate. Run 5's 445 s is mostly the session stop and start
  (313 s, of which 96 s were the owner's two approvals) and the app becoming ready.
- Run 1's RPO of 4 s is the best case (the disaster right after a backup); run 2's 255 s is
  the honest number for a disaster late in the 5-minute interval.
- The first two fresh-node runs failed and their records stay: the restore started before
  the new node's bootstrap had installed the backup timer, and stopped before it changed
  anything. Run 4 was made before the fix was merged and failed the same way. Since the fix
  `restore.sh` stops with a clear message in that case and the drill step waits for the
  bootstrap (10 s in run 5). A real restore on a replaced node would have hit the same gap.
- `BackupTooOld` fired 973 s and 976 s after the last successful backup, inside the
  predicted 960 to 1020 s, and resolved within a minute of the timer running again.

### Limits

One node is one point of backup, and the alert runs on that node too, so a dead node raises
none. A restore cannot go to a moment between two dumps (no point-in-time recovery).
Dumps are made only while a session runs and are kept for about 7 days. What production
would do instead is in ADR 0004.

## Deploying a new image (owner)

Every push to `main` that changes `app/` publishes an image and prints its digest in the
`publish` job summary. To deploy it:

```powershell
python tools/bump_digest.py sha256:<digest> --verify
git switch -c deploy-<short>; git commit -am "Deploy <short>"; git push -u origin deploy-<short>
gh pr create --fill
```

`--verify` runs `gh attestation verify` for the provenance and SBOM attestations and
accepts only images signed by `app.yml` on `main`. The `verify-digest` check repeats that
on the pull request. After the merge, Flux deploys the digest. A rollback is
`git revert` of that merge commit, through a pull request like any other change.

Measured on the real node ([docs/acceptance.md](docs/acceptance.md)): a merged digest
change ran in the cluster after 96 s, and its `git revert` after 75 s.

Pods in namespaces labelled `policy/digest-only=true` (`app`, `db`, `monitoring`,
`monitoring-node`, `flux-system`) are rejected by `deploy/policy/` unless every image is
pinned with `@sha256:`.

## Security review

`.claude/agents/public-repo-security.md` is a read-only Claude Code subagent for this
public repository. Run it before every push and after any change to workflows, `infra/`,
`deploy/` or the Dockerfile: in Claude Code, ask it to *use the public-repo-security agent*.

Secrets are also checked twice by gitleaks with this repository's rules
(`.gitleaks.toml`: the defaults plus AWS account IDs, ARNs with an account and personal
e-mail addresses): the `pre-commit` hook on every local commit, and the `secrets-scan`
workflow over the whole history on every pull request and push to `main` (also for
commits made without the hook). On pull requests it uses the rules from `main`, fails
on a `.gitleaksignore` and ignores `gitleaks:allow` comments; a change to the workflow
itself still needs the owner's review. Its job `gitleaks` is a required check in the
ruleset.

The bootstrap state stays local and gitignored. Keep `terraform.tfstate` somewhere safe,
or re-import if lost.
