#!/bin/bash
# oom-kill, cleanup: delete the injector and wait until the app has all its replicas
# ready again. The killed container was already restarted by the kubelet: that restart
# is the mitigation Kubernetes does by itself. Anything already gone is skipped.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

kube -n app delete pod "$OOM_POD" --ignore-not-found --wait=true --timeout=60s >/dev/null
rc=0
kube -n app rollout status deploy/app --timeout=180s >/dev/null || rc=$?
ready=$(kube -n app get deploy app -o jsonpath='{.status.readyReplicas}/{.spec.replicas}')
rm -f "$RL_STATE/oom-kill"
emit cleaned drill oom-kill injector "$(kube -n app get pod "$OOM_POD" -o name 2>/dev/null || echo absent)" app_ready "$ready"
exit "$rc"
