#!/bin/bash
# restore-db, verify (read-only): whether the database "app" exists, its rows, highest id
# and checksum (the query of the app's /items/checksum), what the app answers through its
# Service, what prepare and inject recorded, the backup timer and the metric file, then
# the health. Nothing here changes anything.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/restore-db

exists=$(drill_psql postgres -c "SELECT count(*) FROM pg_database WHERE datname = '$DB_NAME'" 2>/dev/null || echo unknown)
rows=-
max_id=-
checksum=-
if [[ "$exists" == 1 ]]; then
  if sum=$(db_checksum 2>/dev/null); then
    read -r rows max_id checksum <<<"$sum"
  fi
fi
read -r app_http app_rows _ app_checksum_value <<<"$(app_checksum)"

prepared=$(state_get checksum)
matches=unknown
if [[ -n "$prepared" && "$checksum" != - ]]; then
  matches=false
  [[ "$checksum" == "$prepared" ]] && matches=true
fi
emit state drill restore-db database_exists "$([[ "$exists" == 1 ]] && echo true || echo false)" \
  rows "$rows" max_id "$max_id" checksum "$checksum" \
  app_http "$app_http" app_rows "$app_rows" app_checksum "$app_checksum_value" \
  prepared_checksum "${prepared:-none}" prepared_rows "$(state_get rows)" matches_prepared "$matches" \
  disaster_at "$(state_get disaster_at)" rows_before "$(state_get rows_before)"
section timer head 300 systemctl show rl-backup.timer -p ActiveState -p SubState
section backup-metric head 400 cat "$BACKUP_PROM"
health
