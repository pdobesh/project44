#!/bin/bash
# oom-kill, verify (read-only): the target container's last termination (OOMKilled,
# exit code 137) and restart count, the app pods, the injector, then the health.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

pod=none
before="?"
if [[ -r "$RL_STATE/oom-kill" ]]; then
  read -r pod before <"$RL_STATE/oom-kill"
fi
injector=$(kube -n app get pod "$OOM_POD" -o jsonpath='{.status.phase}' 2>/dev/null || echo absent)
emit state drill oom-kill target "$pod" restarts_before "$before" injector "$injector"

if [[ "$pod" != none ]]; then
  section target head 400 kube -n app get pod "$pod" \
    -o jsonpath='{range .status.containerStatuses[*]}{.name} ready={.ready} restarts={.restartCount} last={.lastState.terminated.reason}/{.lastState.terminated.exitCode}/{.lastState.terminated.finishedAt}{"\n"}{end}'
fi
section app-pods head 600 kube -n app get pods -l app.kubernetes.io/name=app --no-headers \
  -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[0].ready,RESTARTS:.status.containerStatuses[0].restartCount,LAST:.status.containerStatuses[0].lastState.terminated.reason'
if [[ "$injector" != absent ]]; then
  section injector-log tail 400 kube -n app logs "$OOM_POD" --tail=6
fi
health
