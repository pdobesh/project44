# AppPodRestarting

**Severity:** warning. **Golden signals:** saturation (memory), errors.

## Meaning

The `app` container of a pod in namespace `app` restarted at least once in the last
5 minutes. The alert fires after 1 minute and resolves about 5 minutes after the last
restart, when the restart leaves the 5-minute window.

```promql
sum by (namespace, pod) (
  increase(kube_pod_container_status_restarts_total{namespace="app", container="app"}[5m])
) > 0
```

## Impact

While the container restarts, its pod is not ready and the other replica carries the
traffic (2 replicas). Repeated restarts of both replicas cause errors
([app-high-error-rate.md](app-high-error-rate.md)).

## Diagnose

Commands run on the node; see [Getting to the cluster](README.md#getting-to-the-cluster).

1. Why did the container stop last time?

   ```bash
   k -n app get pod <pod> -o jsonpath='{.status.containerStatuses[0].lastState.terminated}'; echo
   ```

   - `reason: OOMKilled`, `exitCode: 137`: the container used more memory than its limit
     (`128Mi`). Go to step 2.
   - `reason: Error` with another exit code: the process failed. Read the logs (step 3).
   - Liveness probe failures in the events: the app stopped answering `/health`.

2. Memory: the limit and what the container used.

   ```bash
   k -n app get pod <pod> -o jsonpath='{.spec.containers[0].resources}'; echo
   prom 'query?query=container_memory_working_set_bytes%7Bnamespace%3D%22app%22%2Ccontainer%3D%22app%22%7D'
   ```

3. Logs of the previous run, and the events:

   ```bash
   k -n app logs <pod> --previous --tail=50
   k -n app get events --sort-by=.lastTimestamp | tail -20
   ```

4. Is something unusual running in the namespace, such as a one-off pod?

   ```bash
   k -n app get pods -o wide
   ```

## Mitigate

- One restart that recovered: no action; the alert resolves on its own.
- Something drives memory up (a client calling `/debug/alloc`): stop that client. The
  restarted container starts with empty memory.
- Restarts under normal load: raise the memory limit or fix the leak, as a pull request
  to `deploy/app/` (not by hand: Flux would undo it).

## Verify

Both pods are `Ready` and their restart counts no longer grow:

```bash
k -n app get pods -l app.kubernetes.io/name=app
```

The alert resolves about 5 minutes after the last restart.

## Known causes

- **Drill `oom-kill`**: a one-off pod calls `/debug/alloc` on one app pod until it holds
  more than its 128 MiB limit. The kernel kills the container (`OOMKilled`, exit code
  137) and the kubelet restarts it. The drill's cleanup deletes the one-off pod.
