#!/bin/bash
# Restore the database "app" from the newest backup that started before a given time.
#   restore.sh --before <yyyy-mm-ddThh:mm:ssZ> [--yes]
# Without --yes it only prints the backup it would use and exits 2. --before has no
# default: a fresh node would otherwise restore its own empty dumps.
# Runs as root on the node: the restore-db drill runs it through drill.sh; the owner may
# run it by hand. Safe to run twice: the result is the same database, and each run first
# saves the database it replaces under postgres/pre-restore/.
# Exit codes: 0 restored, 1 failed, 2 bad arguments, or no --yes.
#
# Steps; each exits on error, and nothing in the database changes before step 6:
#  1. pick the backup: keys under postgres/app/ only, each checked against the key
#     pattern; the newest whose time is before --before, that has its .sha256, and is not
#     back-dated (LastModified within 10 minutes of the time in its name). A listing with
#     a key twice or a line that is not "key<TAB>time" (a key name with a tab or newline,
#     made to fake another key's LastModified) stops the restore;
#  2. stop rl-backup.timer and take the backup lock (waits for a running backup); an EXIT
#     trap releases the lock, starts the timer again if it was running, and removes the
#     temporary directory, on every exit path. A node whose bootstrap has not finished has
#     no timer unit yet: the restore stops here (stage "timer"), because the timer that
#     user_data enables later would start a backup in the middle of it;
#  3. download the dump and its .sha256 into the temporary directory; check the dump's
#     own LastModified again (from the download, not the listing), the checksum, the gzip
#     stream, and that the dump is complete;
#  4. if the database "app" exists, dump it to postgres/pre-restore/ (create-only);
#  5. load the backup into a new, empty database "app_restore" in one transaction
#     (ON_ERROR_STOP): a failed load changes nothing, "app" is still there;
#  6. drop "app" and rename "app_restore" to "app" (from the maintenance database
#     "postgres"). The app cannot write into a half-restored database: until the rename
#     there is no "app" with the restored data, so it cannot create an empty table there;
#  7. print rows, max id and checksum (the query of the app's /items/checksum).
# Nothing printed holds the bucket name, the account ID or row contents: errors of aws,
# kubectl and psql pass mask(), and psql runs terse, without CONTEXT lines.
# shellcheck source=node/backup-lib.sh
. "$(dirname "$(readlink -f "$0")")/backup-lib.sh"

RESTORE_DB=app_restore

usage() {
  emit error reason "usage: restore.sh --before <yyyy-mm-ddThh:mm:ssZ> [--yes]"
  exit 2
}

before=
yes=
while (($# > 0)); do
  case "$1" in
  --before)
    (($# >= 2)) || usage
    before=$2
    shift 2
    ;;
  --yes)
    yes=1
    shift
    ;;
  *) usage ;;
  esac
done
[[ "$before" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] || usage
before_s=$(date -u -d "$before" +%s 2>/dev/null) || usage

started=$(date -u +%s)
work=$(mktemp -d)
err="$work/stderr"
timer_stopped=
timer_was=
on_exit() {
  local rc=$?
  if [[ -n "$timer_stopped" ]]; then
    exec 8>&- # the lock: a backup the timer starts at once must not find it held
    if [[ "$timer_was" == active ]]; then
      systemctl start rl-backup.timer || rc=1
    fi
    emit timer unit rl-backup.timer state "$(systemctl is-active rl-backup.timer || true)" before "$timer_was"
  fi
  rm -rf -- "$work" || true
  exit "$rc"
}
trap on_exit EXIT

# fail <stage> [detail]: one record (details already masked), exit 1.
fail() {
  log restore_failed stage "$1" detail "${2:-}"
  exit 1
}

# psql_maint <sql>...: statements in the maintenance database "postgres", one by one.
psql_maint() {
  local args=() sql
  for sql in "$@"; do args+=(-c "$sql"); done
  db_exec psql -X -q -A -t --username="$DB_USER" --dbname=postgres -v ON_ERROR_STOP=1 \
    -v VERBOSITY=terse -v SHOW_CONTEXT=never "${args[@]}"
}

# psql_errors: the captured psql errors without CONTEXT or DETAIL lines (they can quote
# a row), masked.
psql_errors() {
  tail_masked <(grep -vE '^(CONTEXT|DETAIL|HINT):' "$err" || true)
}

# 1. Pick the backup.
bucket=$(backup_bucket 2>"$err") || fail identity "$(tail_masked "$err")"
aws s3api list-objects-v2 --bucket "$bucket" --prefix "$BACKUP_PREFIX" \
  --query 'Contents[].[Key, LastModified]' --output text >"$work/list" 2>"$err" ||
  fail list "$(tail_masked "$err")"

declare -A listed=()
while IFS=$'\t' read -r k modified extra; do
  [[ "$k" == None && -z "$modified" ]] && continue # an empty prefix
  [[ -n "$k" && -n "$modified" && -z "$extra" ]] ||
    fail list "a listing line is not key<TAB>time: a key with a tab or newline in its name?"
  [[ -z "${listed[$k]:-}" ]] || fail list "a key is listed twice: a key with a newline in its name?"
  listed[$k]=1
done <"$work/list"

best=
best_s=0
skipped=0
while IFS=$'\t' read -r k modified; do
  [[ "$k" =~ $BACKUP_KEY_RE ]] || continue
  t=${k#"${BACKUP_PREFIX}app-"}
  t=${t%.sql.gz}
  t_s=$(date -u -d "${t:0:4}-${t:4:2}-${t:6:2}T${t:9:2}:${t:11:2}:${t:13:2}Z" +%s 2>/dev/null) || continue
  ((t_s < before_s)) || continue
  [[ -n "${listed[$k.sha256]:-}" ]] || continue
  modified_s=$(date -u -d "$modified" +%s 2>/dev/null) || continue
  if ((modified_s - t_s > 600 || t_s - modified_s > 600)); then
    skipped=$((skipped + 1))
    continue
  fi
  if ((t_s > best_s)); then
    best=$k
    best_s=$t_s
  fi
done <"$work/list"
[[ -n "$best" ]] || fail select "no backup with a checksum before $before (back-dated keys skipped: $skipped)"
backup_at=$(date -u -d "@$best_s" +%FT%TZ)
name=${best#"$BACKUP_PREFIX"}

if [[ -z "$yes" ]]; then
  emit would_restore key "$best" backup_at "$backup_at" before "$before" skipped_backdated "$skipped"
  exit 2
fi
log restore_start key "$best" backup_at "$backup_at" before "$before" skipped_backdated "$skipped"

# 2. No backup while the database is being replaced: a dump of a half-restored database
# must never become the newest backup. user_data installs the timer as its last step: on a
# fresh node it is missing until the bootstrap is done.
[[ "$(systemctl show -p LoadState --value rl-backup.timer 2>/dev/null)" == loaded ]] ||
  fail timer "rl-backup.timer is not installed: the node's bootstrap has not finished; wait for 'bootstrap done' in /var/log/project44-bootstrap.log"
timer_was=$(systemctl is-active rl-backup.timer || true)
timer_stopped=1
systemctl stop rl-backup.timer
install -d -m 0700 "$BACKUP_STATE"
exec 8>"$BACKUP_LOCK"
flock -w 240 8 || fail lock "a backup is still running after 240 s"

# 3. Download and check, before anything in the database changes. The LastModified the
# download returns is the object's own, whatever the listing said.
modified=$(aws s3api get-object --bucket "$bucket" --key "$best" --query LastModified --output text \
  "$work/$name" 2>"$err") || fail download "$(tail_masked "$err")"
modified_s=$(date -u -d "$modified" +%s 2>/dev/null) || fail download "no LastModified"
((modified_s - best_s <= 600 && best_s - modified_s <= 600)) ||
  fail select "the chosen backup is back-dated: LastModified $modified"
aws s3api get-object --bucket "$bucket" --key "$best.sha256" "$work/$name.sha256" >/dev/null 2>"$err" ||
  fail download "$(tail_masked "$err")"
# Exactly one line "<sha256>  <this file's name>", as rl-backup.sh writes it.
sum_line=$(head -c 200 "$work/$name.sha256")
[[ "$sum_line" =~ ^([0-9a-f]{64})\ \ (app-[0-9]{8}T[0-9]{6}Z\.sql\.gz)$ ]] ||
  fail checksum "the .sha256 object is not one checksum line"
want=${BASH_REMATCH[1]}
[[ "${BASH_REMATCH[2]}" == "$name" ]] || fail checksum "the .sha256 object names another file"
got=$(sha256sum "$work/$name" | cut -d ' ' -f 1)
[[ "$got" == "$want" ]] || fail checksum "the dump does not match its .sha256"
gzip -t "$work/$name" 2>"$err" || fail checksum "$(tail_masked "$err")"
dump_end=$(zcat "$work/$name" | tail -n 10)
[[ "$dump_end" == *$'\n-- PostgreSQL database dump complete\n'* ]] || fail checksum "the dump is not complete"
log restore_checked key "$best" sha256 match

# 4. Save the database this restore replaces, if there is one.
db_wait_ready 120 2>"$err" || fail pod-ready "$(tail_masked "$err")"
exists=$(psql_maint "SELECT count(*) FROM pg_database WHERE datname = '$DB_NAME'" 2>"$err") ||
  fail inspect "$(psql_errors)"
pre_key=none
if [[ "$exists" == 1 ]]; then
  pre_name="app-$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
  pre_key="$PRE_RESTORE_PREFIX$pre_name"
  db_dump 2>"$err" | gzip -9 >"$work/$pre_name" || fail pre-restore "$(tail_masked "$err")"
  (cd "$work" && sha256sum "$pre_name" >"$pre_name.sha256")
  put_new "$work/$pre_name" "$bucket" "$pre_key" 2>"$err" || fail pre-restore "$(tail_masked "$err")"
  put_new "$work/$pre_name.sha256" "$bucket" "$pre_key.sha256" 2>"$err" ||
    fail pre-restore "$(tail_masked "$err")"
  log pre_restore key "$pre_key" size_bytes "$(stat -c %s "$work/$pre_name")"
  rm -f -- "$work/$pre_name"
fi

# 5. Load into a new, empty database; one transaction, the first error stops it.
psql_maint "DROP DATABASE IF EXISTS $RESTORE_DB WITH (FORCE)" \
  "CREATE DATABASE $RESTORE_DB OWNER $DB_USER" >/dev/null 2>"$err" || fail create "$(psql_errors)"
if ! zcat "$work/$name" | db_exec psql -X -q --username="$DB_USER" --dbname="$RESTORE_DB" \
  -v ON_ERROR_STOP=1 -v VERBOSITY=terse -v SHOW_CONTEXT=never --single-transaction \
  >/dev/null 2>"$err"; then
  detail=$(psql_errors)
  psql_maint "DROP DATABASE IF EXISTS $RESTORE_DB WITH (FORCE)" >/dev/null 2>&1 || true
  fail load "$detail"
fi

# 6. Swap: the app's requests fail between the two statements, then see the restored data.
psql_maint "DROP DATABASE IF EXISTS $DB_NAME WITH (FORCE)" \
  "ALTER DATABASE $RESTORE_DB RENAME TO $DB_NAME" >/dev/null 2>"$err" || fail swap "$(psql_errors)"

# 7. What is there now.
sum=$(db_checksum 2>"$err") || fail checksum-query "$(psql_errors)"
read -r rows max_id checksum <<<"$sum"
log restore_done key "$best" backup_at "$backup_at" rows "$rows" max_id "$max_id" \
  checksum "$checksum" pre_restore_key "$pre_key" duration_seconds "$(($(date -u +%s) - started))"
