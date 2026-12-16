# AppHighErrorRate

**Severity:** critical. **Golden signal:** errors.

## Meaning

More than 5 % of the requests that `loadgen` sent to `app:80/work` in the last minute got
no 2xx answer: an HTTP error status, or no answer at all (`code="error"`: connection
refused, timeout, DNS failure). The alert fires after the condition has lasted 1 minute.

```promql
sum(rate(loadgen_requests_total{code!~"2.."}[1m]))
  / sum(rate(loadgen_requests_total[1m])) > 0.05
```

`loadgen` is the client. It measures what a user of the Service would see, including
failures that never reach the app and so never show in the app's own
`http_requests_total`.

## Impact

Requests to the app fail. In this lab the only client is `loadgen`, so nobody outside the
cluster notices; the same failure in production is an outage for users.

## Diagnose

Commands run on the node; see [Getting to the cluster](README.md#getting-to-the-cluster).

1. Which results are failing?

   ```bash
   prom 'query?query=sum%20by%20(code)(rate(loadgen_requests_total%5B1m%5D))'
   ```

   - Only `error`: requests do not reach the app. Go to step 2.
   - `5xx`: the app answers but fails. Go to step 4.

2. Does the Service point at ready pods, on the right port?

   ```bash
   k -n app get pods -o wide
   k -n app get svc app -o jsonpath='{.spec.ports}'; echo
   k -n app get endpointslices -l kubernetes.io/service-name=app -o wide
   ```

   The Service's `targetPort` must be `http` (container port 8080). Endpoints on another
   port mean the Service points where nothing listens.

3. What changed recently? Flux applies `main`:

   ```bash
   k -n flux-system get gitrepository,kustomization
   ```

   On the laptop: `git log --oneline -5 -- deploy/app`. A merge shortly before the alert
   started is the first suspect.

4. App logs and restarts:

   ```bash
   k -n app logs -l app.kubernetes.io/name=app --tail=50
   k -n app get pods -l app.kubernetes.io/name=app \
     -o custom-columns=NAME:.metadata.name,RESTARTS:.status.containerStatuses[0].restartCount
   ```

## Mitigate

- A bad change in git: revert it with a pull request (`git revert <sha>`, PR, rebase
  merge). Flux applies `main` within about 1–2 minutes of the merge. Do not fix the
  cluster by hand: Flux would put the bad state back.
- A change in the cluster that is not in git (drift), with Flux suspended for it: check
  `k -n flux-system get kustomization app` (`SUSPENDED`), then resume Flux
  (`k -n flux-system patch kustomization app --type=merge -p '{"spec":{"suspend":null}}'`,
  or the drill's cleanup step): Flux puts git's state back.
- Pods not ready or crashing: see [app-pod-restarting.md](app-pod-restarting.md).

## Verify

The ratio falls below 5 % within a minute of the fix and the alert resolves on the next
evaluation: `prom alerts` no longer lists `AppHighErrorRate`, and the `app` scrape
targets are up again ([target-down.md](target-down.md)).

## Known causes

- **Drill `bad-release`**: the Service's `targetPort` points at a port nothing listens
  on, changed in the cluster while Flux's `app` is suspended (the same change as a pull
  request is stopped by the required `flux` check). Every request ends with
  `code="error"`, and `TargetDown` for job `app` fires too. Fixed by resuming Flux, which
  restores git's state.
