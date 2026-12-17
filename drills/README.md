# Drills

Each drill is a folder with one script per step, run on the node as root by
[`node/drill.sh`](../node/drill.sh) through the SSM document `project44-rl-drill`:

```
drills/<drill>/prepare.sh   record what the drill needs before the fault (restore-db only)
drills/<drill>/inject.sh    cause the fault
drills/<drill>/restore.sh   the recovery, timed (restore-db only)
drills/<drill>/verify.sh    show its effect (read-only)
drills/<drill>/cleanup.sh   undo it; every step tolerates "already gone"
drills/<drill>/expected.json   the alert and the detection time expected
drills/<drill>/README.md    hypothesis, steps, what to look at
```

`node/drill.sh <drill> <step> [<before>]`: `before` is `none` (default) or a UTC time
`yyyy-mm-ddThh:mm:ssZ`; only `restore-db` `restore` reads it (exported as `RL_BEFORE`). The
shared helpers of the two backup drills are in [`node/drill-db-lib.sh`](../node/drill-db-lib.sh).

| Drill | Fault | Expected alert |
|---|---|---|
| `disk-full` | a deleted file held open fills a 1 GiB drill filesystem at `/var/lib/rl-drill` | `DrillFilesystemAlmostFull` |
| `oom-kill` | a one-off pod drives one app container over its memory limit | `AppPodRestarting` |
| `bad-release` | a merged change points the app Service at a port nothing listens on | `AppHighErrorRate`, `TargetDown` |
| `restore-db` | the database `app` is dropped; it is restored from the newest backup before the disaster | none: RPO and RTO are measured |
| `silent-stop` | the backup timer is stopped and nothing says so | `BackupTooOld` (both runs with the rule; see the drill's README) |

`bad-release` is made on the node as drift (Flux's `app` suspended): the same change as
a pull request is stopped by the required `flux` check. See its README.

Scripts print JSON lines (`emit` in [`node/lib.sh`](../node/lib.sh)) with UTC
timestamps from the node's clock, and nothing secret: their output is published as
drill evidence after `tools/redact.py`. The events `tools/drill.py` reads:

| Event | Printed by | Meaning |
|---|---|---|
| `inject_start` | `inject` | about to cause the fault |
| `injected` | `inject` | the alert's condition holds from now: **t_inject** (`oom-kill` also gives `killed_at`, the kubelet's time of the kill) |
| `state` | `verify` | whether the fault is present |
| `mitigated` | `cleanup` | the fault is gone: **t_mitigated** |
| `cleaned` | `cleanup` | everything the drill made is removed |
| `health` | `verify` | `ok: true` when the node and cluster are normal and nothing is left over |
| `section` | any | output of one read-only command, cut to a budget |
| `error` | any | the step failed; exit code 1 (2: bad arguments or no usable `Before`, 4: another step running) |
| `prepare_start`, `prepared` | `restore-db` `prepare` | 20 rows written; the backup that holds them (`backup_key`, `backup_at`) with `rows`, `max_id`, `checksum` |
| `injected` (`restore-db`) | `inject` | the database is dropped: `disaster_at`, `rows_before`, `max_id_before`, `checksum_before`, `late_rows` |
| `restore_started`, `restored` | `restore` | `restore_started_at`; then `backup_key`, `rows_after`, `checksum_after`, `verified_at`: the app answers with the restored checksum |
| `injected` (`silent-stop`) | `inject` | the timer is stopped: `last_success_at`, `last_success_age_seconds` |

`restore-db` and `silent-stop` document their other fields in their READMEs. `restore.sh`'s
own records (`restore_start`, `restore_checked`, `pre_restore`, `restore_done`, `timer`) are
passed through by `restore-db` `restore`.

`expected.json` holds the hypothesis in numbers: the alerts, the reference event
(`detect_from`) and the expected and maximum seconds to firing and to resolved.
