#!/bin/bash
# oom-kill, inject: a one-off pod (rl-oom-injector, the app image by digest, restricted)
# calls /debug/alloc?mb=32 on one app pod, by pod IP so every call reaches the same
# container, until the connection drops: the container goes over its 128 MiB limit and
# the kernel kills it. The step waits for the kill and reports when it happened.
# Flux does not prune the injector: it is not in Flux's inventory.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

if kube -n app get pod "$OOM_POD" -o name >/dev/null 2>&1; then
  emit error reason "already injected: run cleanup first"
  exit 1
fi

# The target: the first ready app pod by name.
target=$(kube -n app get pods -l app.kubernetes.io/name=app \
  -o jsonpath='{range .items[*]}{.metadata.name} {.status.podIP} {.status.containerStatuses[?(@.name=="app")].ready} {.status.containerStatuses[?(@.name=="app")].restartCount}{"\n"}{end}' |
  awk '$3 == "true"' | sort | head -n 1)
read -r pod ip _ restarts <<<"$target"
if [[ ! "${pod:-}" =~ ^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$ || ! "${ip:-}" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]]; then
  emit error reason "no ready app pod"
  exit 1
fi
image=$(kube -n app get deploy app -o jsonpath='{.spec.template.spec.containers[?(@.name=="app")].image}')

# Exit codes of the injector: 0 the connection dropped (killed), 1 still alive or an
# HTTP error, 3 drill hooks are off (404).
script='import sys, urllib.request, urllib.error
url = sys.argv[1] + "/debug/alloc?mb=32"
for i in range(1, 41):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            print(i, r.status, r.read().decode(), flush=True)
    except urllib.error.HTTPError as e:
        print(i, "http", e.code, flush=True)
        sys.exit(3 if e.code == 404 else 1)
    except Exception as e:
        print(i, "connection lost:", type(e).__name__, flush=True)
        sys.exit(0)
print("still alive after 40 calls", flush=True)
sys.exit(1)'

install -d -m 0700 "$RL_STATE"
printf '%s %s\n' "$pod" "$restarts" >"$RL_STATE/oom-kill"
emit inject_start drill oom-kill target "$pod" restarts_before "$restarts"

jq -n --arg name "$OOM_POD" --arg image "$image" --arg target "$pod" \
  --arg url "http://$ip:8080" --arg script "$script" '{
  apiVersion: "v1", kind: "Pod",
  metadata: {
    name: $name, namespace: "app",
    labels: {"app.kubernetes.io/name": $name, "rl-drill": "oom-kill"},
    annotations: {"rl-drill/target": $target}
  },
  spec: {
    restartPolicy: "Never",
    activeDeadlineSeconds: 300,
    automountServiceAccountToken: false,
    enableServiceLinks: false,
    terminationGracePeriodSeconds: 1,
    securityContext: {
      runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001,
      seccompProfile: {type: "RuntimeDefault"}
    },
    containers: [{
      name: "injector",
      image: $image,
      command: ["/usr/bin/python", "-c", $script, $url],
      securityContext: {
        allowPrivilegeEscalation: false,
        readOnlyRootFilesystem: true,
        capabilities: {drop: ["ALL"]}
      },
      resources: {
        requests: {cpu: "10m", memory: "32Mi"},
        limits: {cpu: "100m", memory: "64Mi"}
      }
    }]
  }
}' | kube create -f - >/dev/null

now=$restarts
for _ in $(seq 1 90); do
  now=$(kube -n app get pod "$pod" -o jsonpath='{.status.containerStatuses[?(@.name=="app")].restartCount}' 2>/dev/null || echo "$restarts")
  ((now > restarts)) && break
  sleep 1
done
if ((now <= restarts)); then
  emit error reason "app container not restarted within 90 s" target "$pod"
  section injector-log tail 600 kube -n app logs "$OOM_POD" --tail=10
  exit 1
fi
last=$(kube -n app get pod "$pod" \
  -o jsonpath='{.status.containerStatuses[?(@.name=="app")].lastState.terminated.reason} {.status.containerStatuses[?(@.name=="app")].lastState.terminated.exitCode} {.status.containerStatuses[?(@.name=="app")].lastState.terminated.finishedAt}')
read -r reason code finished <<<"$last"
# killed_at is the kernel's kill as the kubelet recorded it (second precision).
emit injected drill oom-kill target "$pod" reason "${reason:-?}" exit_code "${code:-?}" \
  killed_at "${finished:-?}" restarts_before "$restarts" restarts_after "$now"
section injector-log tail 400 kube -n app logs "$OOM_POD" --tail=6
