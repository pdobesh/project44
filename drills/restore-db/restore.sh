#!/bin/bash
# restore-db, restore: the recovery, timed. Runs node/restore.sh with --before set to
# the time drill.sh passed (RL_BEFORE, a UTC time), or, if that is "none", to the
# disaster_at that inject stored on this node. With neither (a fresh node, or no inject
# yet) it exits 2: a restore never defaults to "now". Then it polls the app's
# /items/checksum through the app Service's ClusterIP every 2 s, at most 5 minutes, until
# the app answers 200 with the checksum restore.sh printed. That moment is verified_at:
# RTO = verified_at - disaster_at. restore.sh's own records are passed through unchanged.
# Exit codes: 0 verified, 1 failed, 2 no usable --before, restore.sh's code if it fails.
# shellcheck source=node/drill-db-lib.sh
. "${RL_HERE:?run through node/drill.sh}/drill-db-lib.sh"
STATE_FILE=$RL_STATE/restore-db
POLL_SECONDS=2
VERIFY_SECONDS=300
TIME_RE='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'

before=${RL_BEFORE:-none}
source_of=argument
if [[ "$before" == none ]]; then
  before=$(state_get disaster_at)
  source_of=stored
fi
if [[ ! "$before" =~ $TIME_RE ]]; then
  emit error reason "no Before and no disaster_at stored on this node: pass the time of the damage as Before"
  exit 2
fi

out=$(mktemp)
trap 'rm -f -- "$out"' EXIT

restore_started_at=$(ts)
emit restore_started drill restore-db before "$before" before_from "$source_of" restore_started_at "$restore_started_at"
rc=0
"$RL_HERE/restore.sh" --before "$before" --yes >"$out" || rc=$?
cat "$out"
if ((rc != 0)); then
  emit error reason "restore.sh failed" rc "$rc"
  exit "$rc"
fi

done_line=$(jq -c 'select(.event == "restore_done")' "$out" | tail -n 1)
if [[ -z "$done_line" ]]; then
  emit error reason "restore.sh printed no restore_done record"
  exit 1
fi
backup_key=$(jq -r '.key' <<<"$done_line")
backup_at=$(jq -r '.backup_at' <<<"$done_line")
want=$(jq -r '.checksum' <<<"$done_line")

deadline=$((SECONDS + VERIFY_SECONDS))
verified_at=
while :; do
  answer=$(app_checksum)
  read -r code rows_after max_id_after checksum_after <<<"$answer"
  if [[ "$code" == 200 && "$checksum_after" == "$want" ]]; then
    verified_at=$(ts)
    break
  fi
  ((SECONDS < deadline)) || break
  sleep "$POLL_SECONDS"
done
if [[ -z "$verified_at" ]]; then
  emit error reason "the app did not return the restored checksum within $VERIFY_SECONDS s" \
    last_http "$code" last_rows "$rows_after"
  exit 1
fi

emit restored drill restore-db restore_started_at "$restore_started_at" backup_key "$backup_key" \
  backup_at "$backup_at" rows_after "$rows_after" max_id_after "$max_id_after" \
  checksum_after "$checksum_after" verified_at "$verified_at"
