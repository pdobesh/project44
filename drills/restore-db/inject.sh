#!/bin/bash
# restore-db, inject: the disaster. Five late rows are written (after the last backup, so
# they are what the restore will lose), the state is recorded, and the database "app" is
# dropped from the maintenance database with its connections terminated. From then on the
# app's /items answers 500. disaster_at is whole seconds UTC, the format restore.sh's
# --before takes, and is taken after the late rows and before the drop: a backup that
# started before it holds nothing from after it. It is stored for the restore step.
# Refuses to run without the record of "prepare": a drop that no backup is known to cover.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/restore-db
LATE_ROWS=5

if [[ -z "$(state_get checksum)" ]]; then
  emit error reason "no record of prepare on this node: run prepare first"
  exit 1
fi
emit inject_start drill restore-db late_rows "$LATE_ROWS" prepared_backup "$(state_get backup_key)"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
insert_rows "drill-$stamp-late" "$LATE_ROWS" || {
  emit error reason "the late rows could not be inserted"
  exit 1
}
sum=$(db_checksum) || {
  emit error reason "the checksum could not be read"
  exit 1
}
read -r rows_before max_id_before checksum_before <<<"$sum"

disaster_at=$(date -u +%FT%TZ)
state_set disaster_at "$disaster_at"
state_set rows_before "$rows_before"
state_set checksum_before "$checksum_before"

drill_psql postgres -c "DROP DATABASE $DB_NAME WITH (FORCE)" >/dev/null
# The database is gone: this record's ts is shortly after disaster_at.
emit injected drill restore-db late_rows "$LATE_ROWS" rows_before "$rows_before" \
  max_id_before "$max_id_before" checksum_before "$checksum_before" disaster_at "$disaster_at"
