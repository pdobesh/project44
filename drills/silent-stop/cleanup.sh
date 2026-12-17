#!/bin/bash
# silent-stop, cleanup: start the timer and wait for one successful backup (at most 6
# minutes). The fault is over when the metric moves: `mitigated` is printed then, and the
# alert BackupTooOld resolves after the next scrape and evaluation. systemd runs a timer
# whose last run is long ago at once when it starts, so this usually takes under a minute.
# If nothing was injected on this node (no state file) and the timer is active, only
# `cleaned` is printed. Anything already gone is skipped.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/silent-stop

injected=$(state_get injected)
if [[ -z "$injected" ]] && systemctl is-active --quiet rl-backup.timer; then
  emit cleaned drill silent-stop timer active waited no
  exit 0
fi

started=$(date -u +%s)
systemctl start rl-backup.timer
# "after started - 1": a dump that starts in this very second counts (the timer was
# stopped, so no earlier dump can have started in it).
if ! metric=$(wait_backup_after "$((started - 1))" "$BACKUP_WAIT_SECONDS"); then
  emit error reason "no successful backup within $BACKUP_WAIT_SECONDS s after the timer started" \
    timer "$(systemctl is-active rl-backup.timer || true)" last_success "$(metric_ts)"
  exit 1
fi
# The metric moved: this record's ts is the drill's t_mitigated.
emit mitigated drill silent-stop last_success_at "$(iso_at "$metric")" \
  waited_seconds "$(($(date -u +%s) - started))"
rm -f -- "$STATE_FILE" "$STATE_FILE.tmp"
emit cleaned drill silent-stop timer "$(systemctl is-active rl-backup.timer || true)" waited yes
