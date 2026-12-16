# Drill: bad-release

**Fault:** a bad change points the app Service at port 8081, where nothing listens. The
Service keeps its endpoints and the pods stay ready, but every connection through the
Service is refused.

**Alerts:** [`AppHighErrorRate`](../../runbooks/app-high-error-rate.md) (loadgen sees
errors) and [`TargetDown`](../../runbooks/target-down.md) (Prometheus scrapes the app
through the same Service).

## Why the change is made on the node

The plan was a pull request with [`broken.patch`](broken.patch) that passes CI and that
Flux applies. It does not pass: the required check `flux` runs the commit in kind and
fails when the app's scrape targets are down and loadgen gets no answers. That is the
first result of this drill, shown once by hand (below).

So the drill brings the same change into the cluster as drift: `inject` suspends Flux's
Kustomization `app` (otherwise Flux would restore git's state at its next reconcile)
and changes the Service. `cleanup` resumes Flux, and Flux restoring git is the fix:
nothing is repaired by hand. This can be run like the other drills, three times.

## Hypothesis (written before the first run)

| Interval | Expected | Max | Why |
|---|---|---|---|
| `injected` → `TargetDown` firing | 120 s | 180 s | the app's next scrape fails (30 s) + evaluation (30 s) + `for: 1m` |
| `injected` → `AppHighErrorRate` firing | 135 s | 210 s | loadgen's next scrape (30 s) shows the errors, the 1-minute error ratio passes 5 % at the next evaluation (30 s) + `for: 1m` |
| `mitigated` → both resolved | 90 s | 150 s | `TargetDown` at the next scrape and evaluation; `AppHighErrorRate` once the errors leave the 1-minute window |

No pod restarts are expected: the probes go to the pods directly.

## Steps

| Step | What it does |
|---|---|
| `inject` | refuses if Flux's `app` is already suspended or the Service already changed; suspends the Kustomization `app`; sets the Service's `targetPort` to 8081; prints `injected` |
| `verify` | the Service's target port, whether Flux is suspended, the endpoint ports, loadgen's results over 2 minutes, `up` of the app's targets, then `health` |
| `cleanup` | resumes the Kustomization `app` and asks Flux to reconcile now; waits up to 5 minutes until the Service points at `http` again and prints `mitigated` |

If `cleanup` is forgotten, Flux stays suspended for the app: later changes to
`deploy/app` are not applied and `health` lists `flux-app-suspended`. Stopping the
session ends it too (every start is a fresh node).

## Once, by hand: CI stops the same change

```bash
cd /mnt/c/pokusy/project44 && git switch main && git pull --ff-only
git switch -c drill/bad-release-pr && git apply drills/bad-release/broken.patch
git commit -am "app: Service targetPort 8081 (drill, do not merge)" && git push -u origin drill/bad-release-pr
gh pr create --fill
```

Expected: the check `flux` fails (`job app: 0 targets up`, no loadgen successes) and
the pull request cannot be merged. Note the time it took, then close it:

```bash
gh pr close drill/bad-release-pr --delete-branch && git switch main && git branch -D drill/bad-release-pr
```

## What to look at

- The runbooks: endpoints present and ready, but on the wrong port.
- Grafana: loadgen results by code (`error` = connection refused), `up` for job `app`.
- How long Flux takes to restore git once resumed (`mitigated` - `cleanup` start).

## Safety

Only the app Service changes, inside the cluster (ClusterIP). Resuming Flux restores
exactly what git has.
