#!/bin/bash
# restore-db, prepare: put 20 known rows into the database, wait until a backup that
# started after them has succeeded, and record what that backup holds. The restore is
# judged against this record: after it, the database must have exactly this checksum.
# The rows are named drill-<UTC time>-<n>. The wait is for the metric file's value to
# move past the second the rows were committed: a dump already running at that moment
# does not count, because it may not contain them. At most 6 minutes (the timer's
# interval plus the dump). Starts a new state file: what an earlier run stored is gone.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/restore-db
ROWS=20

emit prepare_start drill restore-db rows "$ROWS"
db_wait_ready 60 || {
  emit error reason "postgres-0 is not Ready"
  exit 1
}
state_init

stamp=$(date -u +%Y%m%dT%H%M%SZ)
insert_rows "drill-$stamp" "$ROWS" || {
  emit error reason "the rows could not be inserted"
  exit 1
}
# The rows are committed. A dump whose start second is later than this one contains them.
inserted=$(date -u +%s)

if ! metric=$(wait_backup_after "$inserted" "$BACKUP_WAIT_SECONDS"); then
  emit error reason "no successful backup within $BACKUP_WAIT_SECONDS s" \
    timer "$(systemctl is-active rl-backup.timer || true)" last_success "$(metric_ts)"
  exit 1
fi

# Nothing writes between the dump and this read, so the database still is that backup.
sum=$(db_checksum) || {
  emit error reason "the checksum could not be read"
  exit 1
}
read -r rows max_id checksum <<<"$sum"

key=$(backup_key_at "$metric")
state_set backup_key "$key"
state_set backup_at "$(iso_at "$metric")"
state_set rows "$rows"
state_set max_id "$max_id"
state_set checksum "$checksum"

emit prepared drill restore-db backup_key "$key" backup_at "$(iso_at "$metric")" rows "$rows" \
  max_id "$max_id" checksum "$checksum" inserted_rows "$ROWS" wait_seconds "$(($(date -u +%s) - inserted))"
