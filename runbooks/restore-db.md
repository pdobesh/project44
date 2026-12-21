# Restore the database from backup

Not an alert runbook: no alert points here. Use it when the database `app` is damaged,
dropped or lost (a bad migration, a wrong command, a lost volume, a replaced node) and the
newest good copy is in the backup bucket. The same procedure is the drill
[`restore-db`](../drills/restore-db/README.md), which measures it.

## What you need

- A running session: `python3 tools/session.py start` (you approve it in the environment
  `infra`). On a replaced node, wait until `postgres-0` and the app are Ready
  (`python3 tools/drill.py evidence cluster`) **and** the node's bootstrap is done: `python3
  tools/drill.py evidence backup` shows the `timer` section `active`. The bootstrap installs
  the backup timer as its last step, minutes after the app is Ready; until then the restore
  stops at stage `timer` (the SSM step waits for it up to 5 minutes by itself). Found by
  `restore-db` runs 3 and 4, see [drills/restore-db/README.md](../drills/restore-db/README.md).
- The AWS profile `project44-rl-operator` (bootstrap output `operator_aws_config`).
- **The time of the damage** in UTC, as `yyyy-mm-ddThh:mm:ssZ`. This is the one input that
  matters: the restore takes the newest backup that **started before** it. Take the
  moment before the first bad write or the drop, not the moment you noticed. When in
  doubt, take an earlier time: a restore with an earlier time loses a little more data,
  one with a later time can bring the damage back.
- No password. The scripts reach the database through `postgres-0`'s own socket.

## Look first (read-only)

```bash
python3 tools/drill.py evidence backup
python3 tools/drill.py evidence cluster
```

`backup` shows the newest keys, their times and the age of the last success; `cluster`
shows whether `postgres-0` is Ready and the app answers. If the database is merely slow or
the pod is not Ready, this is not a restore: see [target-down.md](target-down.md) and
[app-high-error-rate.md](app-high-error-rate.md).

## Dry run: which backup would be used

In a Session Manager shell on the node ([Getting to the cluster](README.md#getting-to-the-cluster)):

```bash
sudo /opt/rl/node/restore.sh --before 2026-12-17T14:30:00Z
echo "exit $?"
```

Without `--yes` it changes nothing: it prints `would_restore` with `key`, `backup_at`,
`before` and `skipped_backdated`, and exits 2. Check that `backup_at` is where you expect
it, that is, shortly before the damage. `backup_at` is also the point you will be back at:
everything written after it is lost (the RPO). `skipped_backdated` above 0 means the
script ignored keys whose upload time does not fit the time in their name; look at why
before you go on.

If it exits 1 with `restore_failed`, `stage` `select`, there is no verified backup before that
time. Do not pick a later time to make it "work": see "If it is not what you expect".

## Restore

From the owner's WSL, through the SSM document (the path that also waits for the app and
measures the restore; the operator role cannot start a shell on the node):

```bash
P=project44-rl-operator
id=$(aws ec2 describe-instances --profile $P \
  --filters Name=tag:Project,Values=project44 Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
cmd=$(aws ssm send-command --profile $P --instance-ids "$id" \
  --document-name project44-rl-drill \
  --parameters 'Drill=restore-db,Step=restore,Before=2026-12-17T14:30:00Z' \
  --query Command.CommandId --output text)
aws ssm get-command-invocation --profile $P --command-id "$cmd" --instance-id "$id" \
  --query '[Status,StandardOutputContent]' --output text
```

Run the last command again until `Status` is no longer `InProgress` (a restore takes
minutes; the document's timeout is 15 minutes). `Success` means the restore ended and the
app answered. `Failed`, `TimedOut` or `Cancelled` mean: run nothing again yet. Take the
evidence first (`python3 tools/drill.py evidence cluster` and `evidence backup`), read the
last records above, and find out whether the database was replaced (`swap` passed) before you
decide. The document is named after the drill because the drill uses the same script;
`Step=restore` with `Before=<time>` is a real restore.

Emergency path for the owner, in a Session Manager shell on the node:
`sudo /opt/rl/node/restore.sh --before <time> --yes`. It prints the same records, without
the wait for the app that the SSM step adds.

## Read the output

One JSON line per event, in this order:

| Event | Meaning |
|---|---|
| `bootstrap_wait` | (SSM step only) how long it waited for the node's bootstrap (`waited_seconds`; 0 on a node that is up) |
| `restore_start` | the backup chosen (`key`, `backup_at`), the time you gave |
| `restore_checked` | its SHA-256 file matches, the gzip stream is intact and pg_dump's completion line is present: nothing in the database has changed yet |
| `pre_restore` | the database being replaced was saved under `postgres/pre-restore/` (`key`, `size_bytes`); absent when there was no database `app` |
| `restore_done` | the restored database: `rows`, `max_id`, `checksum`, `pre_restore_key`, `duration_seconds` |
| `timer` | `rl-backup.timer` is back (`state: active`, `before: active`) |
| `restored` | (SSM step only) the app's `/items/checksum` answered 200 with the same checksum: `verified_at` |

A failure prints `restore_failed` with a `stage` and a masked `detail`, and exits 1. The
database is untouched up to and including `pre-restore`. A failed `load` drops its
half-loaded copy and leaves `app` as it was. Only `swap`, the last two statements, replaces
the database, and the script checks it afterwards.

| `stage` | Usual cause |
|---|---|
| `identity`, `list`, `download` | no route or no role for S3; see [backup-too-old.md](backup-too-old.md) for `AccessDenied` |
| `select` | no verified backup before `Before`, or a back-dated key was chosen |
| `timer` | `rl-backup.timer` is not installed: the node's bootstrap has not finished (`bootstrap done` in `/var/log/project44-bootstrap.log`). Nothing was downloaded or changed; wait and run it again |
| `lock` | a backup was still running after 240 s |
| `checksum` | the dump does not match its `.sha256`, is not a valid gzip or is incomplete: that backup is unusable, pick an earlier `Before` |
| `pod-ready`, `inspect` | `postgres-0` is not Ready |
| `pre-restore` | the copy of the old database could not be uploaded; nothing was replaced |
| `create`, `load` | the dump does not load; `app` is still there |
| `swap` | the drop or rename failed; check the database before you do anything else |
| `checksum-query` | the database was already replaced, but the check query after it failed: look at `evidence cluster` and the app's answer before you run anything again |

## What "verified" means

`restored` carries `verified_at`: the app's `/items/checksum` returned the same `rows`,
`max_id` and `checksum` that `restore_done` printed. That proves the app reads the database
that was restored, not that the data is what you wanted. Check yourself:

- `backup_at` is before the damage and close to it; the loss is `time of damage - backup_at`.
- `rows` and `max_id` are plausible for that time. You know the data; a count of 0, or a
  `max_id` far from what you remember, means the wrong backup.
- `python3 tools/drill.py evidence cluster` shows the app Ready and no new alert.

## If it is not what you expect

Stop. Do not run it again with the same time hoping for a different result: it will pick the
same backup. And do not read the data to "check": the checksum and the counts are the
evidence.

- The state you wanted is **before** this backup: run again with an earlier `Before`. Each
  run first saves the database it replaces, so the earlier restore is safe, and the
  copy of the damaged database from the first run stays in the bucket.
- The state you wanted is **after** this backup: it is gone; that is the RPO. The copy under
  `pre-restore` holds the database as it was just before the restore, including anything
  written after the backup. `restore.sh` reads only `postgres/app/`, so it cannot load that
  copy: getting rows out of it is manual work outside this runbook, and the lifecycle
  removes it after 7 days (the node cannot delete it).
- Nothing before the damage verifies: the backups themselves may be damaged. Stop, keep the
  node and the bucket as they are, and delete nothing.

## Expected time and loss

| | Target | See |
|---|---|---|
| RPO | 300 s, worst case 300 s plus the dump's duration | PLAN.md D16 |
| RTO, running node | 900 s from the damage to `verified_at` | |
| RTO, fresh node | 1800 s, including two approvals of `session.yml` | |

The measured values per run are in the README, section "Disaster recovery".

## What not to do

- Do not read the Secret with the password and do not look for it.
- Do not download a dump to a laptop. Dumps stay in the bucket and, during a restore, in a
  temporary directory on the node.
- Do not run `DROP DATABASE`, `psql` or `pg_dump` by hand to "help": the script keeps the
  order that leaves a working database at every step.
- Do not delete, overwrite or re-upload objects in the bucket, and do not change the bucket
  policy, the lifecycle or the node's role.
- Do not stop `rl-backup.timer`. The script stops it and starts it again on every exit.
- Do not run a restore to test something. That is the drill.
- Do not paste raw output into an issue, a commit or a pull request: this repository is
  public. The records above are masked; nothing else is.

## After

- `rl-backup.timer` is `active` (the `timer` record, or `python3 tools/drill.py evidence backup`),
  and a new backup appears within 5 minutes: it is the first one of the restored database.
- If the damage had a cause, fix it in git (a pull request) before the next change.
- Write down the time of the damage, `backup_at`, the loss and the duration. They are the
  numbers the next drill compares with.
