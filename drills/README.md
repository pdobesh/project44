# Drills

Each drill is a folder with one script per step, run on the node as root by
[`node/drill.sh`](../node/drill.sh) through the SSM document `project44-rl-drill`:

```
drills/<drill>/inject.sh    cause the fault
drills/<drill>/verify.sh    show its effect (read-only)
drills/<drill>/cleanup.sh   undo it; every step tolerates "already gone"
drills/<drill>/expected.json   the alert and the detection time expected
drills/<drill>/README.md    hypothesis, steps, what to look at
```

| Drill | Fault | Expected alert |
|---|---|---|
| `disk-full` | a deleted file held open fills a 1 GiB drill filesystem at `/var/lib/rl-drill` | `DrillFilesystemAlmostFull` |
| `oom-kill` | a one-off pod drives one app container over its memory limit | `AppPodRestarting` |
| `bad-release` | a merged change points the app Service at a port nothing listens on | `AppHighErrorRate`, `TargetDown` |

`bad-release` is made on the node as drift (Flux's `app` suspended): the same change as
a pull request is stopped by the required `flux` check. See its README.

Scripts print JSON lines (`emit` in [`node/lib.sh`](../node/lib.sh)) with UTC
timestamps from the node's clock, and nothing secret: their output is published as
drill evidence after `tools/redact.py`. The events `tools/drill.py` reads:

| Event | Printed by | Meaning |
|---|---|---|
| `inject_start` | `inject` | about to cause the fault |
| `injected` | `inject` | the alert's condition holds from now: **t_inject** (`oom-kill` also gives `killed_at`, the kubelet's time of the kill) |
| `state` | `verify` | whether the fault is present |
| `mitigated` | `cleanup` | the fault is gone: **t_mitigated** |
| `cleaned` | `cleanup` | everything the drill made is removed |
| `health` | `verify` | `ok: true` when the node and cluster are normal and nothing is left over |
| `section` | any | output of one read-only command, cut to a budget |
| `error` | any | the step failed; exit code 1 (2: bad arguments, 4: another step running) |

`expected.json` holds the hypothesis in numbers: the alerts, the reference event
(`detect_from`) and the expected and maximum seconds to firing and to resolved.
