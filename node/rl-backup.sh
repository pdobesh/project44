#!/bin/bash
# rl-backup.service, every 5 minutes (rl-backup.timer): dump the database "app" and upload
# it with its checksum as two new objects in the backup bucket:
#   postgres/app/app-<UTC yyyymmddTHHMMSSZ>.sql.gz          pg_dump --format=plain | gzip -9
#   postgres/app/app-<UTC yyyymmddTHHMMSSZ>.sql.gz.sha256   sha256sum of the file above
# The time in the key is the start of the dump. Both uploads are create-only (If-None-Match),
# which the bucket policy requires of the node: an existing backup is never overwritten.
# Only when both uploads succeed are the metrics written (node-exporter's textfile
# collector), so a failed or missing run leaves the old timestamp and BackupTooOld sees
# its age. Exit codes: 0 done, 1 failed (metrics untouched).
# shellcheck source=node/backup-lib.sh
. "$(dirname "$(readlink -f "$0")")/backup-lib.sh"

key=none

# fail <stage> [detail]: one record (details already masked), exit 1.
fail() {
  log backup_failed key "$key" stage "$1" detail "${2:-}"
  exit 1
}

install -d -m 0700 "$BACKUP_STATE"
# A restore holds this lock while it works; a backup then must not run.
exec 8>"$BACKUP_LOCK"
flock -n 8 || fail lock "a restore or another backup is running"

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
err="$work/stderr"

log backup_start

db_wait_ready 60 2>"$err" || fail pod-ready "$(tail_masked "$err")"
bucket=$(backup_bucket 2>"$err") || fail identity "$(tail_masked "$err")"

# The time in the key is taken right before pg_dump starts its snapshot: a restore
# "--before T" then never gets changes made more than a second or two after T.
started=$(date -u +%s)
name="app-$(date -u -d "@$started" +%Y%m%dT%H%M%SZ).sql.gz"
key="$BACKUP_PREFIX$name"

db_dump 2>"$err" | gzip -9 >"$work/$name" || fail dump "$(tail_masked "$err")"
size=$(stat -c %s "$work/$name")
# No size floor: the dump of an empty database (a fresh node) is a few hundred bytes. A
# plain dump that ran to the end says so in its last lines (followed, since PostgreSQL
# 17.6, by an \unrestrict line); an empty or cut stream does not.
gzip -t "$work/$name" 2>"$err" || fail dump "$(tail_masked "$err")"
dump_end=$(zcat "$work/$name" | tail -n 10)
[[ "$dump_end" == *$'\n-- PostgreSQL database dump complete\n'* ]] || fail dump "the dump is not complete"

(cd "$work" && sha256sum "$name" >"$name.sha256")

put_new "$work/$name" "$bucket" "$key" 2>"$err" || fail upload "$(tail_masked "$err")"
put_new "$work/$name.sha256" "$bucket" "$key.sha256" 2>"$err" ||
  fail upload-checksum "$(tail_masked "$err")"

finished=$(date -u +%s)
duration=$((finished - started))
# Written next to the target and renamed, so the collector never reads half a file
# (it reads *.prom only).
prom="$TEXTFILE_DIR/rl_backup.prom"
cat >"$prom.tmp" <<EOF
# HELP rl_backup_last_success_timestamp_seconds Start of the last successful backup, Unix time.
# TYPE rl_backup_last_success_timestamp_seconds gauge
rl_backup_last_success_timestamp_seconds $started
# HELP rl_backup_last_size_bytes Compressed size of the last successful backup.
# TYPE rl_backup_last_size_bytes gauge
rl_backup_last_size_bytes $size
# HELP rl_backup_last_duration_seconds Duration of the last successful backup.
# TYPE rl_backup_last_duration_seconds gauge
rl_backup_last_duration_seconds $duration
EOF
chmod 0644 "$prom.tmp"
mv -f "$prom.tmp" "$prom"

log backup_done key "$key" backup_at "$(date -u -d "@$started" +%FT%TZ)" \
  size_bytes "$size" duration_seconds "$duration"
