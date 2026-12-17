# shellcheck shell=bash disable=SC2034 # the constants are used by the scripts that source this
# Shared by rl-backup.sh and restore.sh. Sourced, never run.
#
# Neither script ever sees the database password: pg_dump and psql run inside the pod
# postgres-0 over its local socket. Neither prints the bucket name or the account ID:
# everything that comes back from aws, kubectl, pg_dump or psql goes through mask().

# Brief 3's lib.sh: set -euo pipefail, LC_ALL=C, KUBECONFIG, ts, emit, kube.
# shellcheck source=node/lib.sh
. "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/lib.sh"

# The project runs in this one region (the account's SCP allows no other).
export AWS_REGION=eu-north-1 AWS_PAGER=""

BACKUP_PREFIX=postgres/app/
PRE_RESTORE_PREFIX=postgres/pre-restore/
# app-<UTC yyyymmddTHHMMSSZ>.sql.gz: the time is the dump's start.
BACKUP_KEY_RE='^postgres/app/app-[0-9]{8}T[0-9]{6}Z\.sql\.gz$'
DB_NS=db
DB_POD=postgres-0
DB_CONTAINER=postgres
DB_NAME=app
DB_USER=app

# State of the backup unit (StateDirectory=rl-backup): kubectl's cache, the lock that
# keeps a backup and a restore apart, and the short run log the evidence profile reads.
BACKUP_STATE=${BACKUP_STATE:-/var/lib/rl-backup}
BACKUP_LOCK=$BACKUP_STATE/lock
BACKUP_RUNLOG=$BACKUP_STATE/runs.jsonl
TEXTFILE_DIR=${TEXTFILE_DIR:-/var/lib/node_exporter/textfile}

# mask: stdin to stdout with every 12-digit number (the account ID, also inside the
# bucket name and ARNs), instance ID and IPv4 address replaced, so that no output names
# the account, the bucket or the node (S3's AccessDenied quotes the role session, which
# is the instance ID; kubectl errors quote node addresses).
mask() {
  # Instance IDs first: a digit-heavy one would otherwise leave a fragment around the
  # 12-digit account rule.
  sed -E -e 's/\bi-[0-9a-f]{8,17}\b/<instance>/g' \
    -e 's/[0-9]{12}/<account>/g' -e 's/[A-Za-z0-9.-]*-backup-<account>/<bucket>/g' \
    -e 's/\b([0-9]{1,3}\.){3}[0-9]{1,3}\b/<ip>/g'
}

# tail_masked <file> [lines]: the last lines of a captured stderr, masked, one string.
tail_masked() {
  tail -n "${2:-6}" "$1" 2>/dev/null | mask | tr '\n' ' ' | cut -c1-600
}

# backup_bucket: <project>-backup-<account>, the account from the node's own role
# (sts get-caller-identity needs no permission). Printed only into a variable.
backup_bucket() {
  local account
  account=$(aws sts get-caller-identity --query Account --output text)
  [[ "$account" =~ ^[0-9]{12}$ ]] || return 1
  echo "project44-backup-$account"
}

# log <event> [key value]...: emit to stdout (the journal, or SSM's output) and append
# the same line to the run log, which keeps its last 200 lines.
log() {
  local line
  line=$(emit "$@")
  echo "$line"
  if [[ -d "$BACKUP_STATE" ]]; then
    echo "$line" >>"$BACKUP_RUNLOG"
    if (($(wc -l <"$BACKUP_RUNLOG") > 400)); then
      tail -n 200 "$BACKUP_RUNLOG" >"$BACKUP_RUNLOG.tmp" && mv -f "$BACKUP_RUNLOG.tmp" "$BACKUP_RUNLOG"
    fi
  fi
}

# db_wait_ready [seconds]: until postgres-0 is Ready.
db_wait_ready() {
  kube -n "$DB_NS" wait --for=condition=Ready "pod/$DB_POD" --timeout="${1:-60}s" >/dev/null
}

# db_exec <command...>: run a command in the postgres container (stdin passed through).
db_exec() {
  kube -n "$DB_NS" exec -i "$DB_POD" -c "$DB_CONTAINER" -- "$@"
}

# db_dump: plain SQL of the database "app" on stdout. --clean and --create are not
# used: restore.sh recreates the database itself, then loads into it.
db_dump() {
  db_exec pg_dump --username="$DB_USER" --no-password --format=plain --no-owner --no-privileges "$DB_NAME"
}

# The query the app's GET /items/checksum runs (PLAN.md Phase 3), for the drills and the
# restore: "<rows> <max_id> <checksum>".
DB_CHECKSUM_SQL="SELECT count(*), coalesce(max(id), 0), coalesce(md5(string_agg(id || ':' || name || ':' || extract(epoch from created_at)::text, ',' ORDER BY id)), 'empty') FROM items"

# db_checksum: "<rows> <max_id> <checksum>" of the database "app"; "0 0 empty" while the
# app has not created its table yet. -X: no psqlrc; -A -t: values only.
db_checksum() {
  local has
  has=$(db_exec psql -X -q -A -t --username="$DB_USER" --dbname="$DB_NAME" -v ON_ERROR_STOP=1 \
    -v VERBOSITY=terse -v SHOW_CONTEXT=never -c "SELECT to_regclass('public.items') IS NOT NULL")
  if [[ "$has" != t ]]; then
    echo "0 0 empty"
    return 0
  fi
  db_exec psql -X -q -A -t -F ' ' --username="$DB_USER" --dbname="$DB_NAME" -v ON_ERROR_STOP=1 \
    -v VERBOSITY=terse -v SHOW_CONTEXT=never -c "$DB_CHECKSUM_SQL"
}

# put_new <file> <bucket> <key>: create the object; refused if the key exists
# (If-None-Match: *, required for the node by the bucket policy).
put_new() {
  aws s3api put-object --bucket "$2" --key "$3" --body "$1" --if-none-match '*' \
    --query ETag --output text >/dev/null
}
