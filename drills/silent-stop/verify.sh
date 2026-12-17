#!/bin/bash
# silent-stop, verify (read-only): the timer, how old the last successful backup is
# (from the metric file, the value BackupTooOld uses), whether Prometheus has the rule
# BackupTooOld loaded and what state it is in, the alert series, then the health.
# After cleanup the timer must be active, the age small and the alert inactive.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/silent-stop

# rule_state: the state (inactive, pending, firing) of the alerting rule BackupTooOld in
# Prometheus, or "absent" while the rule is not loaded (before it is merged).
rule_state() {
  local state
  state=$(prom 'rules?type=alert' | jq -r '[.data.groups[].rules[] | select(.name == "BackupTooOld") | .state] | first // "absent"')
  echo "${state:-unknown}"
}

last=$(metric_ts)
now=$(date -u +%s)
age=-1
last_at=none
if [[ "$last" =~ ^[0-9]+$ ]]; then
  age=$((now - last))
  last_at=$(iso_at "$last")
fi
rule=$(rule_state 2>/dev/null || echo unknown)
injected=$(state_get injected)
since=-
[[ -n "$injected" ]] && since=$((now - injected))

emit state drill silent-stop timer "$(systemctl is-active rl-backup.timer || true)" \
  timer_enabled "$(systemctl is-enabled rl-backup.timer || true)" \
  last_success_at "$last_at" metric_age_seconds "$age" seconds_since_inject "$since" \
  rule_present "$([[ "$rule" != absent && "$rule" != unknown ]] && echo true || echo false)" alert_state "$rule"
section alert-series head 400 prom_query 'ALERTS{alertname="BackupTooOld"}'
section backup-metric head 400 cat "$BACKUP_PROM"
health
