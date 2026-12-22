# Drill: restore-db

**Fault:** the database `app` is dropped (as if the volume were lost or someone ran the
wrong command). The app's `/items` answers 500. The only copy is in the backup bucket.

**Recovery:** [`node/restore.sh`](../../node/restore.sh) loads the newest backup that
started before the disaster. The drill measures how much data is lost (RPO) and how long
the service is without it (RTO), and checks that what came back is exactly the backup.

No alert is expected: this drill measures a recovery, not a detection (`expected.json`
has `"alerts": []`). The alert for a backup that stops is the drill
[`silent-stop`](../silent-stop/README.md).

## Definitions (PLAN.md D15, D16)

| Term | Meaning | Target |
|---|---|---|
| `T_backup` | the dump start in the key of the backup that was restored (`app-<yyyymmddTHHMMSSZ>.sql.gz`) | |
| `disaster_at` | whole seconds UTC, taken by `inject` after the late rows and before the drop | |
| RPO | `disaster_at - T_backup` | 300 s (the timer's interval); worst case 300 s plus the dump duration |
| RTO | `verified_at - disaster_at`; `verified_at` is the first moment the app's `/items/checksum` answers 200 with the checksum of the restored backup | 900 s on a running node, 1800 s with a fresh node (includes two owner approvals, recorded separately) |
| late rows | 5 rows written by `inject` after the backup: the loss that is allowed | |
| pass | `checksum_after` equals the checksum `prepare` recorded **and** `rows_lost` equals the late rows | |

## Steps

Each step runs on the node through `drill.sh restore-db <step> [Before]`; the SSM
document `project44-rl-drill` takes the parameters `Drill`, `Step` and `Before`
(`none`, or a UTC time `yyyy-mm-ddThh:mm:ssZ`).

| Step | What it does |
|---|---|
| `prepare` | inserts 20 rows `drill-<UTC time>-<n>` with `psql` in the pod (creating the table the way the app does if it is not there yet); waits until a backup that started after the insert has succeeded (the metric file's value moves; at most 6 minutes); prints the backup's key and time, the rows, the highest id and the checksum, which are the content of that backup; stores them in the state file `/run/rl-drill/restore-db` |
| `inject` | refuses without the `prepare` record; inserts 5 late rows; prints the rows, highest id and checksum before; stores and prints `disaster_at`; drops `app` from the maintenance database with `WITH (FORCE)` |
| `restore` | waits (at most 5 minutes) until the node's bootstrap is done (`rl-backup.timer` installed, the last step of `user_data`); then runs `restore.sh --before <Before> --yes`: `Before` is the parameter, or, if it is `none`, the `disaster_at` stored by `inject` on this node; with neither (a fresh node) it exits 2. Then polls the app's `/items/checksum` through the app Service's ClusterIP every 2 s (at most 5 minutes) and prints `restored` |
| `verify` | read-only: whether `app` exists, its rows, highest id and checksum, the app's answer, what `prepare` and `inject` recorded, the timer, the metric file, then `health` |
| `cleanup` | makes sure `rl-backup.timer` is active and removes the state file. The `pre-restore` copies stay in the bucket (the node cannot delete; the lifecycle expires them) |

Run `restore` a second time on the warm node, with or without `Before`: the checksum is
unchanged and a `pre-restore` object appears (it is safe to run twice). The first restore on
a warm node leaves none: `inject` has dropped the database, so there is nothing to save.

## Events (JSON lines, node clock)

| Event | Step | Fields |
|---|---|---|
| `prepare_start` | prepare | `rows` |
| `prepared` | prepare | `backup_key`, `backup_at`, `rows`, `max_id`, `checksum`, `inserted_rows`, `wait_seconds` |
| `inject_start` | inject | `late_rows`, `prepared_backup` |
| `injected` | inject | `late_rows`, `rows_before`, `max_id_before`, `checksum_before`, `disaster_at` |
| `bootstrap_wait` | restore | `waited_seconds` (0 on a warm node) |
| `restore_started` | restore | `before`, `before_from` (`argument` or `stored`), `restore_started_at` |
| `restore_start`, `restore_checked`, `pre_restore`, `restore_done`, `timer` | restore | restore.sh's own records, passed through |
| `restored` | restore | `restore_started_at`, `backup_key`, `backup_at`, `rows_after`, `max_id_after`, `checksum_after`, `verified_at` |
| `state` | verify | `database_exists`, `rows`, `max_id`, `checksum`, `app_http`, `app_rows`, `app_checksum`, `prepared_checksum`, `prepared_rows`, `matches_prepared`, `disaster_at`, `rows_before` |
| `cleaned` | cleanup | `timer`, `state_file` |
| `health`, `section`, `error` | any | as in [drills/README.md](../README.md) |

If a backup starts in the second or two between the late rows and the drop, it holds the
late rows: the restore then brings them back, `rows_lost` is 0 and the verdict is `fail`.
Run it again; it is not a defect of the restore.

## Runs (owner), with `tools/drill.py`

```bash
python3 tools/drill.py restore-db --run 1                  # warm node, inject right after prepare
python3 tools/drill.py restore-db --run 2                  # warm node, inject 4 minutes after the backup
python3 tools/drill.py restore-db --run 3 --fresh-node     # session stop and start between inject and restore
python3 tools/drill.py restore-db --run 4 --fresh-node     # run 3 again (made before the fix was merged)
python3 tools/drill.py restore-db --run 5 --fresh-node     # the fresh-node run after the fix
```

Run 3 (2026-12-21) failed, and its record stays: the tool waited for `postgres-0` and the
app, but the new node's `user_data` was still waiting for Flux's `monitoring` and had not
installed `rl-backup.timer` yet (its last step). `restore.sh` could not stop a timer that did
not exist and exited 5 before it downloaded or changed anything. Fixed: `restore.sh` checks
for the timer first and stops at stage `timer` with a clear message, and the drill's
`restore` step waits for the bootstrap (`bootstrap_wait`), at most 5 minutes. The wait counts
in the RTO, as it would in a real restore on a fresh node. Run 4 was made before that fix
was merged: the new node took the scripts from `main` (`user_data` downloads the commit of
the session run), so it failed the same way, which confirms the cause (the new node was up
129 s before postgres-0 and the app were ready, and the timer was still missing). Its record
stays too. Run 5 is the fresh-node run after the fix.

Run 2 waits 240 s between `prepare` and `inject` (`--inject-delay` overrides), so the RPO
is close to the 5-minute interval: the honest number. Run 3 stops and starts the session
(two approvals in the environment `infra`), waits until `postgres-0` and the app are ready
in the `cluster` evidence, and passes `Before` (the stored `disaster_at`) to `restore`,
because the new node has no state.

Evidence: `rl-evidence backup` and `cluster` before and after, every step's output; raw in
`results/raw/<run>/` (gitignored), redacted by `tools/redact.py` into
`results/evidence/<run>/`, and the record is built from the redacted copy only.

## Result record

`results/<UTC yyyymmddTHHMMSSZ>-restore-db-run<N>.json` (PLAN.md section 8):

| Field | Meaning |
|---|---|
| `drill`, `run` | `restore-db`, N |
| `fresh_node` | the session was stopped and started |
| `instance_changed` | the node is another instance (the ID is never written) |
| `backup_key`, `backup_at` | the backup that was restored |
| `rows_at_backup`, `checksum_at_backup` | what `prepare` recorded |
| `late_rows`, `rows_before` | the five late rows; rows before the drop |
| `disaster_at`, `restore_started_at`, `verified_at` | the three moments |
| `rows_after`, `checksum_after` | what the app reports after the restore |
| `rows_lost` | `rows_before - rows_after` |
| `approval_wait_seconds` | both approvals of a fresh-node run together; `null` on a warm node |
| `rpo_seconds`, `rto_seconds` | `disaster_at - T_backup`, `verified_at - disaster_at` |
| `verdict` | `pass` or `fail` (see the table above; a failed step leaves its values `null`) |
| `notes` | what dominated the RTO |

No instance ID, bucket name, account ID or object content is in a record.

## What to look at

- `restore_done` against `prepared`: the same checksum.
- The `pre_restore` record: the old database was saved before it was replaced. It is there
  only when a database `app` existed: on a fresh node (run 5) or in a second restore. Right
  after `inject` on a warm node, `restore_done` shows `pre_restore_key` as `none`.
- The gap between `restore_started_at` and `verified_at`: lock wait, download, load, and the
  first answer of the app.
- Grafana: the app's `/items` errors between `disaster_at` and `verified_at`.

## Safety

Only the database `app` is dropped, on the lab node. The backup bucket is never changed
except by new objects. `restore.sh` is read line by line by the owner before the first run.
