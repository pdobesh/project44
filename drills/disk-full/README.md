# Drill: disk-full

**Fault:** a process holds a deleted file open and fills a filesystem. `df` reports it
full, `du` finds almost nothing, and deleting files does not help.

**Alert:** [`DrillFilesystemAlmostFull`](../../runbooks/drill-filesystem-almost-full.md)
(less than 10 % available on `/var/lib/rl-drill` for 1 minute).

## Hypothesis (written before the first run)

| Interval | Expected | Max | Why |
|---|---|---|---|
| `injected` → alert firing | 105 s | 180 s | node-exporter scrape 30 s + rule evaluation 30 s + `for: 1m` |
| `mitigated` → alert resolved | 45 s | 90 s | next scrape and evaluation; nothing waits on the way back |

No other alert is expected. The chart's `NodeFilesystem*` alerts need the condition for
30 minutes or more, and the node's root filesystem only loses the 1 GiB image.

## Steps

| Step | What it does |
|---|---|
| `inject` | checks at least 3 GiB free on `/`; creates `/var/lib/rl-drill.img` (1 GiB ext4, no reserved blocks), mounts it at `/var/lib/rl-drill` (`nodev,nosuid,noexec`); starts the transient unit `rl-drill-holder`, which fills a file to 96 %, deletes it and keeps it open; waits until `df` shows less than 10 % free and prints `injected` |
| `verify` | `df` against `du`, `lsof +L1` on the mount, the unit's state, then `health` |
| `cleanup` | stops the unit (the space comes back: `mitigated`), unmounts, removes the image; skips what is already gone |

`inject` refuses to run twice; after a failed `inject`, `cleanup` removes whatever was
created.

## What to look at

- The runbook, step by step, as if the alert came at night.
- Grafana *Node Exporter / Nodes*: the filesystem panel for `/var/lib/rl-drill`.
- `verify` before and after `cleanup`: after it, `health` must say `ok: true`.

## Safety

The fill lives in its own 1 GiB image, so the node's root filesystem, the kubelet and
k3s are never short of space. The unit has a stop timeout of 10 s; a node reboot removes
the mount and the unit (the image file stays until `cleanup`).
