#!/bin/bash
# disk-full, inject: a 1 GiB ext4 image mounted at /var/lib/rl-drill and filled by a
# file that the unit rl-drill-holder deletes but keeps open. df shows the filesystem
# full, du shows it empty, and deleting files does not help: only stopping the holder
# gives the space back. The node's root filesystem only loses the 1 GiB image.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

if mountpoint -q "$DISK_MNT" || [[ -e "$DISK_IMG" ]] || systemctl is-active --quiet "$DISK_UNIT"; then
  emit error reason "already injected: run cleanup first"
  exit 1
fi
root_avail=$(df --output=avail -B1 / | tail -n 1 | tr -d ' ')
if ((root_avail < 3 * 1024 * 1024 * 1024)); then
  emit error reason "less than 3 GiB free on /" avail_bytes "$root_avail"
  exit 1
fi

fallocate -l 1G "$DISK_IMG"
chmod 0600 "$DISK_IMG"
# -m 0: no blocks reserved for root, so "available" really reaches the fill level.
mkfs.ext4 -q -F -m 0 -L rl-drill "$DISK_IMG"
install -d -m 0755 "$DISK_MNT"
mount -o loop,nodev,nosuid,noexec "$DISK_IMG" "$DISK_MNT"

size=$(df --output=size -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
# Leave 4 % free: below the alert's 10 %, and the filesystem still accepts writes.
fill=$((avail - size * 4 / 100))
emit inject_start drill disk-full mount "$DISK_MNT" size_bytes "$size" fill_bytes "$fill"

# The holder: open a file, fill it, delete it, keep the descriptor open (sleep inherits
# fd 3). A transient unit, so it outlives this command and cleanup can stop it by name.
# Sandboxed: it can write only to the drill filesystem, and has no network.
# shellcheck disable=SC2016 # $1 and $2 are expanded by the unit's bash, not here
systemd-run --unit "$DISK_UNIT" --collect --quiet \
  -p RequiresMountsFor="$DISK_MNT" -p TimeoutStopSec=10 \
  -p ProtectSystem=strict -p ReadWritePaths="$DISK_MNT" -p ProtectHome=yes \
  -p PrivateTmp=yes -p PrivateNetwork=yes -p NoNewPrivileges=yes \
  /bin/bash -c 'f=$1/fill; exec 3>"$f"; head -c "$2" /dev/zero >&3; rm -f "$f"; exec sleep infinity' \
  "$DISK_UNIT" "$DISK_MNT" "$fill"

filled=
for _ in $(seq 1 120); do
  avail=$(df --output=avail -B1 "$DISK_MNT" | tail -n 1 | tr -d ' ')
  if ((avail * 100 < size * 10)) && [[ ! -e "$DISK_MNT/fill" ]]; then
    filled=1
    break
  fi
  sleep 0.5
done
if [[ -z "$filled" ]]; then
  emit error reason "not filled within 60 s" avail_bytes "$avail" holder "$(systemctl is-active "$DISK_UNIT" || true)"
  exit 1
fi
# From here the alert's condition holds: this record's ts is the drill's t_inject.
emit injected drill disk-full avail_bytes "$avail" size_bytes "$size" \
  avail_pct "$((avail * 100 / size))" holder "$(systemctl is-active "$DISK_UNIT" || true)"
