# Drill: oom-kill

**Fault:** one app container is driven over its memory limit (128 MiB) and killed by the
kernel (`OOMKilled`, exit code 137). The kubelet restarts it.

**Alert:** [`AppPodRestarting`](../../runbooks/app-pod-restarting.md) (an app container
restarted in the last 5 minutes, for 1 minute).

## Hypothesis (written before the first run)

| Interval | Expected | Max | Why |
|---|---|---|---|
| `injected` (the kill) → alert firing | 105 s | 180 s | kube-state-metrics scrape 30 s + rule evaluation 30 s + `for: 1m` |
| kill → alert resolved | 330 s | 420 s | the restart leaves the `increase(...[5m])` window; cleanup does not change it |

The other app replica keeps serving, so `AppHighErrorRate` is not expected (a few
requests to the killed container fail, far below 5 % over a minute). `TargetDown` is not
expected either: the container is back within seconds, the scrape interval is 30 s and
the alert waits 1 minute.

## Steps

| Step | What it does |
|---|---|
| `inject` | picks the first ready app pod; starts the pod `rl-oom-injector` in namespace `app` (the app image by digest, restricted security context, 64 MiB limit, no service account token, deleted after 300 s at the latest) that calls `http://<pod IP>:8080/debug/alloc?mb=32` until the connection drops; waits up to 90 s for the restart and prints `injected` with the kill time recorded by the kubelet |
| `verify` | the target container's last termination and restart count, the app pods, the injector's log, then `health` |
| `cleanup` | deletes the injector, waits until the app has all replicas ready |

The injector calls the pod IP, not the Service, so every call reaches the same
container. Flux does not prune it: it is not in Flux's inventory.

## What to look at

- The runbook: `lastState.terminated.reason`, the memory graph before the kill, events.
- Grafana *Kubernetes / Compute Resources / Pod* for the target pod: memory climbing in
  32 MiB steps to the limit.
- `drill_alloc_bytes` from the app: the memory the drill holds, gone after the restart.

## Safety

`/debug/alloc` exists only with `DRILL_HOOKS=on`, is capped at 4,096 MiB, and the app
has no Service outside the cluster (ClusterIP only, no Ingress). The container limit
keeps the allocation inside its cgroup: the node is never short of memory.
