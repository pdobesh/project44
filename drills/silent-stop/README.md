# Drill: silent-stop

**Fault:** the backup job stops and nothing says so. The timer is stopped (no failed unit,
no error, no log line): the job is simply not run any more, and the last backup gets older.

**Alert:** [`BackupTooOld`](../../runbooks/backup-too-old.md): the age of the last
successful backup is over 900 s for 1 minute (PLAN.md D14, `for: 1m`). Both runs have the
rule. The plan had run 1 before the rule existed, to show what is noticed without it; the
rule was merged with Phase 5, before any run, and the owner chose not to remove it again
(PLAN.md risk 19). That run was not made; "Without the rule" below says what it would have
shown and why.

## Hypothesis (written before the first run)

The age is `time() - rl_backup_last_success_timestamp_seconds`; the metric's value is the
start of the last successful dump, `L`. Nothing runs after the stop, so the value stays.

| Interval | Expected | Window (`max` in `expected.json`) | Arithmetic |
|---|---|---|---|
| last success `L` → firing | about 990 s | 960 s to 1020 s | 900 s threshold + 1 m `for` + up to 30 s evaluation lag: the condition holds from `L + 900 s`, the rule is evaluated every 30 s, so the alert is pending at the first evaluation after that and fires 60 s later |
| `injected` → firing | 990 s − A | 960 s − A to 1020 s − A | `A` is the age of the last backup when the timer is stopped (`last_success_age_seconds`, 0 to about 300 s), so the wait from `injected` is shorter by `A` |
| `mitigated` → resolved | 45 s | up to 90 s | the next scrape of the textfile (30 s) and the next evaluation (30 s); nothing waits on the way back |

Example: the timer is stopped 205 s after the last backup. The alert fires at about
990 − 205 = 785 s after `injected` (755 s to 815 s).

### Without the rule (not measured)

Nothing else in the cluster reacts to a stopped timer: no unit fails, no pod restarts, no
target goes down, and no log line is written, so none of the other alerts can fire. Without
`BackupTooOld` the owner would notice only by looking: the age of the newest object in the
`backup` profile, or the metric's age in the node evidence. Each run records the evidence
for this while the fault lasts: `verify-during`, taken once after the alert fired
(`timer: inactive`, `metric_age_seconds` above 900), and the alert polls in `poll-firing`, where no alert other than
`BackupTooOld` becomes active. It is an inference from those records, not a measurement of a
run without the rule.

## Steps

| Step | What it does |
|---|---|
| `inject` | refuses if the timer is not active; stops `rl-backup.timer`; waits (at most 2 minutes) for a backup that was already running; prints `injected` with `last_success_at` (from the metric file) and `last_success_age_seconds` (`A`) |
| `verify` | read-only: the timer's state, the metric's age, whether Prometheus has the rule `BackupTooOld` loaded and its state (`rule_present`, `alert_state`), the alert series, the metric file, then `health` |
| `cleanup` | starts the timer and waits (at most 6 minutes) for one successful backup: `mitigated`, then `cleaned`. systemd runs a timer whose last run is long ago at once, so this usually takes under a minute. If nothing was injected and the timer is active, it only prints `cleaned` |

## Events

| Event | Step | Fields |
|---|---|---|
| `inject_start` | inject | `last_success` (Unix time) |
| `injected` | inject | `last_success_at`, `last_success_age_seconds`, `timer`, `service` |
| `state` | verify | `timer`, `timer_enabled`, `last_success_at`, `metric_age_seconds`, `seconds_since_inject`, `rule_present`, `alert_state` |
| `mitigated` | cleanup | `last_success_at` (the new backup), `waited_seconds` |
| `cleaned` | cleanup | `timer`, `waited` |
| `health`, `section`, `error` | any | as in [drills/README.md](../README.md) |

## Runs (owner)

```bash
python3 tools/drill.py silent-stop --run 1   # with the rule (deploy/alerts/rules.yaml)
python3 tools/drill.py silent-stop --run 2   # the same again: is the detection time repeatable?
```

`drill.py` checks that `BackupTooOld` is not already active, injects, polls `rl-evidence
alerts` every 30 s until the alert fires (or the window ends), saves the `backup` profile
and `verify` while the fault lasts, runs `cleanup`, and, if the rule exists, polls until the
alert has resolved. It writes `results/<UTC>-silent-stop-run<N>.json` (PLAN.md section 8):
`rule_present`, `inject_at`, `last_success_at`, `detected`, `pending_at`, `firing_at`
(from Prometheus: pending's `activeAt` plus 1 minute), `detection_seconds_from_inject`,
`detection_seconds_from_last_success`, `observation_window_seconds`, `recovered_at`,
`resolved_at`, `verdict`. The verdict is `pass` when the run behaved as hypothesised:
with the rule it fired within the window above (counted from the last success) and resolved.
The tool also handles a run without the rule (`rule_present: false`: `pass` when nothing
fired in the window), which this brief did not make.

## What to look at

- Both runs: `pending_at` and `firing_at` against the arithmetic above, and how far the two
  runs differ (the evaluation lag is the only part that should vary); the runbook's first
  step (the `backup` profile) shows the timer inactive.
- `poll-firing` before the alert: what you would have noticed without it, and when (nothing
  but the growing age).
- After `cleanup`: `verify` shows the timer active, a small age and the alert inactive.

## Safety

Only the timer is stopped; the unit is not disabled and nothing is deleted. If `cleanup` is
forgotten, backups stay off until the session ends (every start is a fresh node) or
`rl-backup.timer` is started by hand.
