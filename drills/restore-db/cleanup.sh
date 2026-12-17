#!/bin/bash
# restore-db, cleanup: make sure the backup timer is active (restore.sh starts it again
# on every exit path; a drill that died in between must not leave backups off) and remove
# the drill's state file. The pre-restore copies in the bucket stay: nothing here deletes
# an object, and the bucket's lifecycle expires them. Anything already gone is skipped.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/restore-db

rc=0
if ! systemctl is-active --quiet rl-backup.timer; then
  systemctl start rl-backup.timer || rc=1
fi
rm -f -- "$STATE_FILE" "$STATE_FILE.tmp"
state=$(systemctl is-active rl-backup.timer || true)
[[ "$state" == active ]] || rc=1
emit cleaned drill restore-db timer "$state" state_file "$([[ -e "$STATE_FILE" ]] && echo yes || echo no)"
exit "$rc"
