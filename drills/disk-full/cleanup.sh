#!/bin/bash
# disk-full, cleanup: stop the holder (the space comes back when its descriptor
# closes), unmount, remove the image. Anything already gone is skipped.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

if systemctl is-active --quiet "$DISK_UNIT" || systemctl is-failed --quiet "$DISK_UNIT"; then
  systemctl stop "$DISK_UNIT" || true
  if mountpoint -q "$DISK_MNT"; then
    size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
    avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
    # The space is back: this record's ts is the drill's t_mitigated.
    emit mitigated drill disk-full avail_pct "$((avail * 100 / size))"
  fi
fi
systemctl reset-failed "$DISK_UNIT" 2>/dev/null || true

if mountpoint -q "$DISK_MNT"; then
  umount "$DISK_MNT" || umount -l "$DISK_MNT"
fi
rmdir "$DISK_MNT" 2>/dev/null || true
rm -f "$DISK_IMG"
emit cleaned drill disk-full holder "$(systemctl is-active "$DISK_UNIT" || true)" \
  mounted "$(mountpoint -q "$DISK_MNT" && echo yes || echo no)" image "$([[ -e "$DISK_IMG" ]] && echo yes || echo no)"
