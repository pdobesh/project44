# TargetDown

**Severity:** warning. **Golden signal:** availability.

## Meaning

Prometheus has not been able to scrape one or more targets of a job for 1 minute
(`up == 0`). There is one alert per namespace and job. It replaces the chart's
`TargetDown` (disabled in the HelmRelease values), which waits 10 minutes.

```promql
count by (namespace, job) (up == 0) > 0
```

## Impact

Prometheus gets no fresh metrics from those targets, so alerts that use them cannot fire.
Often the target is down for its users too: for job `app`, the scrape goes to the same
port as the Service's traffic.

## Diagnose

Commands run on the node; see [Getting to the cluster](README.md#getting-to-the-cluster).

1. Which targets, and what error?

   ```bash
   prom 'targets?state=active' | jq -r '.data.activeTargets[] | select(.health != "up")
     | "\(.labels.namespace) \(.labels.job) \(.scrapeUrl) \(.lastError)"'
   ```

   - `connection refused`: nothing listens on that port (a wrong port, or the process is
     not running).
   - `context deadline exceeded`: the target is too slow or overloaded.
   - `server returned HTTP status`: a wrong path, or the target fails.

2. Are the pods running and ready?

   ```bash
   k -n <namespace> get pods -o wide
   ```

3. For job `app`: does the Service point at the container port? The scrape follows the
   Service's `targetPort`.

   ```bash
   k -n app get svc app -o jsonpath='{.spec.ports}'; echo
   ```

4. What changed recently? `k -n flux-system get kustomization` on the node and
   `git log --oneline -5` on the laptop.

## Mitigate

- A bad change in git: revert it with a pull request. Flux applies `main` within about
  1–2 minutes of the merge.
- Drift with Flux suspended (`SUSPENDED True` in `k -n flux-system get kustomization`):
  resume it; Flux restores git's state.
- A crashing pod: for the app see [app-pod-restarting.md](app-pod-restarting.md); for
  the monitoring stack, `k -n monitoring describe pod <pod>` and its events.

## Verify

The target shows `up` in `prom 'targets?state=active'` and the alert resolves on the next
evaluation.

## Known causes

- **Drill `bad-release`**: the app Service's `targetPort` points at a port nothing
  listens on (changed in the cluster, Flux's `app` suspended), so the `app` job's
  targets are down, together with [AppHighErrorRate](app-high-error-rate.md).
