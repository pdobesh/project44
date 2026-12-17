#!/bin/bash
# silent-stop, inject: the backup job stops and nothing says so. The timer is stopped
# (the unit is not disabled, nothing fails, no log line is written: the job is simply
# not run any more). A backup that is running at that moment is waited for (at most 2
# minutes), so that the last success this step records is really the last one. Prints
# the time of that last success, read from the metric file, and its age now: the alert
# BackupTooOld fires 900 s + 1 min (for: 1m) after the last success, so the detection
# time counted from `injected` is about 990 s minus last_success_age_seconds (900 s + 1 m
# + up to 30 s evaluation lag). Refuses to run when the timer is not active.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/silent-stop

if ! systemctl is-active --quiet rl-backup.timer; then
  emit error reason "rl-backup.timer is not active: already injected, or a node without backups" \
    timer "$(systemctl is-active rl-backup.timer || true)"
  exit 1
fi
emit inject_start drill silent-stop last_success "$(metric_ts)"

systemctl stop rl-backup.timer
# A backup that started before the stop still runs to its end and may move the metric.
for _ in $(seq 1 60); do
  systemctl is-active --quiet rl-backup.service || break
  sleep 2
done
if systemctl is-active --quiet rl-backup.service; then
  emit error reason "rl-backup.service still running after 120 s"
  exit 1
fi

last=$(metric_ts)
now=$(date -u +%s)
state_init
if [[ "$last" =~ ^[0-9]+$ ]]; then
  state_set last_success "$last"
  last_at=$(iso_at "$last")
  age=$((now - last))
else
  last_at=none
  age=-1
fi
state_set injected "$now"

# From here no backup is made: this record's ts is the drill's t_inject.
emit injected drill silent-stop last_success_at "$last_at" last_success_age_seconds "$age" \
  timer "$(systemctl is-active rl-backup.timer || true)" service "$(systemctl is-active rl-backup.service || true)"
