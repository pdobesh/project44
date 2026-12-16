#!/bin/bash
# disk-full, verify (read-only): df against du on the drill filesystem, the deleted file
# that is still open, the holder unit, then the node and cluster health.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

if mountpoint -q "$DISK_MNT"; then
  size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
  avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
  emit state drill disk-full injected true avail_pct "$((avail * 100 / size))"
  section df head 300 df -h "$DISK_MNT"
  section du head 200 du -sh "$DISK_MNT"
  section deleted-open-files head 600 lsof -nP +L1 "$DISK_MNT"
else
  emit state drill disk-full injected false
fi
section holder head 300 systemctl show "$DISK_UNIT" -p ActiveState -p SubState -p ExecMainStartTimestamp
health
