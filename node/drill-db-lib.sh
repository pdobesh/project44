# shellcheck shell=bash disable=SC2034 # the constants are used by the scripts that source this
# Shared by the steps of the drills restore-db and silent-stop (drills/). Sourced, never run.
#
# Builds on backup-lib.sh (db_exec, db_checksum, DB_* constants, BACKUP_* constants) and
# adds what only the drills need: the backup metric, the drill's state file, the app's
# /items/checksum through its Service, and psql helpers. Nothing here reads the database
# password: psql runs inside the pod over its local socket, like the backup does.
# shellcheck source=node/backup-lib.sh
. "${RL_HERE:?run through node/drill.sh}/backup-lib.sh"

# The metric file rl-backup.sh writes; its value is the start of the last successful dump.
BACKUP_PROM="$TEXTFILE_DIR/rl_backup.prom"
BACKUP_METRIC=rl_backup_last_success_timestamp_seconds
# One timer interval (5 min) plus the dump: how long a drill waits for the next backup.
BACKUP_WAIT_SECONDS=360
# The app Service (namespace app, port 80, deploy/app/service.yaml) and the check it serves.
APP_SERVICE_NS=app
APP_SERVICE=app
# The same statement the app runs on first use (PLAN.md Phase 3).
ITEMS_DDL="CREATE TABLE IF NOT EXISTS items (id bigserial PRIMARY KEY, name text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())"

# drill_psql <database> <psql args...>: psql in the pod, as the app role, errors stop it.
drill_psql() {
  local database=$1
  shift
  db_exec psql -X -q -A -t --username="$DB_USER" --dbname="$database" -v ON_ERROR_STOP=1 \
    -v VERBOSITY=terse -v SHOW_CONTEXT=never "$@"
}

# insert_rows <name prefix> <count>: create the table if the app has not yet, then add
# <count> rows named <prefix>-1 ... <prefix>-<count>. The prefix is made by the caller
# from a timestamp, never from outside input.
insert_rows() {
  [[ "$1" =~ ^[A-Za-z0-9-]+$ && "$2" =~ ^[0-9]+$ ]] || return 1
  drill_psql "$DB_NAME" -c "$ITEMS_DDL" \
    -c "INSERT INTO items (name) SELECT '$1-' || g FROM generate_series(1, $2) AS g" >/dev/null
}

# metric_ts: the Unix time in the metric file (the dump start of the last successful
# backup), or nothing while there has been none.
metric_ts() {
  [[ -r "$BACKUP_PROM" ]] || return 0
  awk -v m="$BACKUP_METRIC" '$1 == m && $2 ~ /^[0-9]+$/ { print $2; exit }' "$BACKUP_PROM"
}

# backup_key_at <unix time>: the key rl-backup.sh gave the dump that started at that second.
backup_key_at() {
  echo "${BACKUP_PREFIX}app-$(date -u -d "@$1" +%Y%m%dT%H%M%SZ).sql.gz"
}

# iso_at <unix time>: yyyy-mm-ddThh:mm:ssZ.
iso_at() {
  date -u -d "@$1" +%FT%TZ
}

# wait_backup_after <unix time> <max seconds>: until the metric is greater than the given
# second, which means a dump started after it and finished; prints that metric value.
# Returns 1 on timeout.
wait_backup_after() {
  local after=$1 deadline=$((SECONDS + $2)) v
  while ((SECONDS < deadline)); do
    v=$(metric_ts)
    if [[ "$v" =~ ^[0-9]+$ ]] && ((v > after)); then
      echo "$v"
      return 0
    fi
    sleep 2
  done
  return 1
}

# app_checksum: GET /items/checksum through the app Service's ClusterIP (the way another
# pod would reach it); prints "<http code> <rows> <max_id> <checksum>", with "-" for what
# the answer did not hold ("000 - - -" when nothing answered).
app_checksum() {
  local ip out code body
  ip=$(kube -n "$APP_SERVICE_NS" get service "$APP_SERVICE" -o jsonpath='{.spec.clusterIP}' 2>/dev/null || true)
  if [[ ! "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
    echo "000 - - -"
    return 0
  fi
  out=$(curl -sS --max-time 3 -w '\n%{http_code}' "http://$ip/items/checksum" 2>/dev/null || true)
  code=${out##*$'\n'}
  body=${out%$'\n'*}
  [[ "$code" =~ ^[0-9]{3}$ ]] || code=000
  if [[ "$code" == 200 ]] &&
    body=$(jq -r '[.rows, .max_id, .checksum] | map(tostring) | join(" ")' <<<"$body" 2>/dev/null) &&
    [[ "$body" =~ ^[0-9]+\ [0-9]+\ [0-9a-z]+$ ]]; then
    echo "$code $body"
  else
    echo "$code - - -"
  fi
}

# The drill's state between its steps: lines "<key> <value>", values without spaces, in
# the file STATE_FILE that the step sets before calling these (root only, under RL_STATE).
state_init() {
  install -d -m 0700 "$RL_STATE"
  (umask 077 && : >"$STATE_FILE")
}

# state_set <key> <value>: replace the line of that key.
state_set() {
  local tmp="$STATE_FILE.tmp"
  install -d -m 0700 "$RL_STATE"
  (umask 077 && { [[ ! -f "$STATE_FILE" ]] || awk -v k="$1" '$1 != k' "$STATE_FILE"; } >"$tmp")
  echo "$1 $2" >>"$tmp"
  mv -f "$tmp" "$STATE_FILE"
}

# state_get <key>: the value, or nothing.
state_get() {
  [[ -r "$STATE_FILE" ]] || return 0
  awk -v k="$1" '$1 == k { print $2; exit }' "$STATE_FILE"
}
