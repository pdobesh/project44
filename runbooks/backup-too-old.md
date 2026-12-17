# BackupTooOld

**Severity:** warning. **Golden signal:** availability (of the data: how much a restore
could lose).

## Meaning

Either the newest successful database backup is older than 15 minutes, or no backup has
been recorded although the node booted more than 20 minutes ago. The alert fires after
1 minute of that condition, that is about 16 to 17 minutes after the last successful
backup started.

```promql
(time() - rl_backup_last_success_timestamp_seconds > 900)
  or (absent(rl_backup_last_success_timestamp_seconds)
      and on() (time() - node_boot_time_seconds > 1200))
```

`rl_backup_last_success_timestamp_seconds` is written by `node/rl-backup.sh` into
node-exporter's textfile collector (`/var/lib/node_exporter/textfile/rl_backup.prom`),
only after both uploads (the dump and its checksum) succeeded. The value is the Unix time
the backup started, so a failed or stopped backup leaves the old value and the age grows.
`rl-backup.timer` starts a backup 5 minutes after the previous run, so 15 minutes means
about three runs without a success. The boot guard (20 minutes) keeps a fresh node quiet
until its first backup.

## Impact

Nothing users see: the app keeps running. The newest restore point gets older with every
minute, so a restore now would lose more than the 5-minute target (PLAN.md D16). If the
database is damaged while this alert fires, the data since the last good backup is at
risk.

## Diagnose

Evidence first, from the owner's WSL (it is read-only, and masked so that it holds no
bucket name or account ID):

```bash
python3 tools/drill.py evidence backup
```

or the SSM document `project44-rl-evidence` with `Profile=backup` (the main
[README](../README.md) shows the command, section "Drills over SSM"). It has four
sections:

- `timer`: is `rl-backup.timer` `active`, when is its next run (`NextElapseUSecRealtime`),
  when was the last one (`LastTriggerUSec`), and what did the last run of
  `rl-backup.service` end with (`Result`, `ExecMainStatus`).
- `run-log`: the last 20 lines of `/var/lib/rl-backup/runs.jsonl`, one per event:
  `backup_start`, `backup_done`, or `backup_failed` with a `stage` and a masked `detail`.
  Which stage failed tells the cause (table below).
- `objects`: the 5 newest keys under `postgres/app/` with size and `LastModified`.
  Compare the newest key's time with the metric: new objects but an old metric means the
  upload worked and the metric did not reach Prometheus (see "Metric" below).
- `metrics`: the three `rl_backup_*` lines of the metric file; the first value is the
  Unix time of the last success. If it is missing, no backup has succeeded since the node
  (or the file) was created.

On the node (see [Getting to the cluster](README.md#getting-to-the-cluster)), the same
read-only:

```bash
systemctl status rl-backup.timer rl-backup.service --no-pager
sudo tail -n 20 /var/lib/rl-backup/runs.jsonl
sudo cat /var/lib/node_exporter/textfile/rl_backup.prom
df -h / /var/lib
k -n db get pod postgres-0
```

## Known causes

| `run-log` / `timer` shows | Cause | What to do |
|---|---|---|
| `timer`: not `active`, no recent `backup_start` | The timer is stopped or disabled: a restore stopped it and did not start it again, the owner stopped it, or `user_data` did not reach its last step (check `/var/log/project44-bootstrap.log`). | If no restore is running (`backup_failed` with stage `lock` says one is), start it: `sudo systemctl start rl-backup.timer`. After a failed `user_data`, fix the cause and replace the node. |
| `backup_failed`, stage `lock` | A restore or another backup holds the lock. | Wait for it to end; a restore takes a minute or two. If it persists, a hung process holds `/var/lib/rl-backup/lock`: look for `rl-backup` or a restore in `ps -ef`. |
| `backup_failed`, stage `pod-ready` | `postgres-0` is not Ready, or k3s is down: node restart, the pod is crashing or pending, the PVC is not bound. | `k -n db get pod postgres-0` and `k -n db get events --sort-by=.lastTimestamp`; see also [target-down.md](target-down.md). A database that is down must be fixed first, then the next run succeeds. |
| `backup_failed`, stage `identity` | The node cannot get its AWS identity: no network route to AWS, the instance profile is missing or detached. | `evidence node` for the clock and load; check the instance has its role (owner, in the console or Terraform plan). |
| `backup_failed`, stage `dump` | `pg_dump` failed or its output is incomplete. The usual reasons are a full filesystem (the dump goes to the unit's private `/tmp`, so the root filesystem) or a database that restarted during the dump. | `df -h /` (and `evidence node`, section `disk`). Free space as in [drill-filesystem-almost-full.md](drill-filesystem-almost-full.md); deleted-but-open files are listed in `evidence node`. |
| `backup_failed`, stage `upload` or `upload-checksum` with `AccessDenied` | The node's role or the bucket policy changed: the node may only create objects under `postgres/` with `If-None-Match`. A bootstrap apply or an expired credential is the usual cause. | Compare `infra/bootstrap/backup.tf` with what was last applied (the owner's `plan`). Do not widen the policy to "make it work": find what changed. |
| `backup_failed`, stage `upload` with `PreconditionFailed` or `ConditionalRequestConflict` | **Create-only conflict:** the key already exists. Keys carry the start second of the dump, so two runs in the same second, or a clock that went backwards, collide. The bucket never overwrites, by design. | Usually one run: the next has a new second and succeeds. If it repeats, check the clock: `evidence node`, section `clock`. Never delete or overwrite the existing object. |
| `backup_failed`, stage `upload` with a network error | No route to S3 for a while. | The next run retries; if it persists, look at the node's network and the security group's egress rules. |
| Objects and `backup_done` are recent, the metric is old or missing | **Metric:** the file `rl_backup.prom` was not written or is not scraped: the textfile directory is missing or not mounted into node-exporter, or node-exporter's target is down. | `TargetDown` for the node-exporter job should be firing too; see [target-down.md](target-down.md). Check the directory and the file on the node (command above). |
| Node booted less than 20 minutes ago (alert fires 20 minutes after boot), no `backup_start` yet | The cluster came up slowly: `postgres-0` was not Ready, or Flux has not applied the database. After a reboot of the same node the old metric file survives, so the alert can fire for the few minutes before the first backup of the new boot (4 minutes after boot). | `evidence cluster`; wait for the next run; it resolves with the first success. |

## Mitigate

- Fix the cause in the table, as a pull request when it is in git (Flux or `infra.yml`
  applies it), not by hand on the node.
- To get a restore point now instead of waiting up to 5 minutes, on the node:
  `sudo systemctl start rl-backup.service`. It runs the same script as the timer and
  changes nothing else.

**What not to do**

- Do not read the database password and do not look for it: no step here needs it. The
  scripts reach the database through `postgres-0`'s own socket.
- Do not download a dump to a laptop, not to "look" at it either. Dumps stay in the
  bucket and, during a restore, in a temporary directory on the node. A backup is proven
  by a restore drill, not by opening it.
- Do not delete, overwrite or re-upload objects in the bucket, and do not change the
  bucket policy, the lifecycle or the node's role to get past an error. They are the
  protection against a compromised node erasing its own backups.
- Do not run a restore to "check" something. A restore replaces the database; it is its
  own drill with its own steps.
- Do not run the scripts with `bash -x` or paste raw output into an issue, a pull request
  or a commit: this repository is public, and only masked output (the evidence profile,
  the run log) is safe.
- Do not silence the alert by editing the rule, its threshold or `for`: a backup that
  nobody notices missing is the failure this alert exists for.
- Do not stop `rl-backup.timer` without a reason and without starting it again.

## Verify

`python3 tools/drill.py evidence backup` shows a new `backup_done`, a new pair of keys
(the dump and its `.sha256`) and a larger first metric value. The alert resolves on the
first evaluation after Prometheus has scraped the new value, about a minute later:

```bash
prom 'query?query=time()-rl_backup_last_success_timestamp_seconds'
```

returns a few minutes at most.

## Drill

- **`silent-stop`**: the backup timer is stopped on the node and nothing else changes: no
  pod, no target and no alert reports it. After about 16 to 17 minutes this alert fires; the
  drill's cleanup starts the timer again, and the first new backup resolves the alert.
