#!/bin/bash
# Entry point of the SSM document <project>-rl-evidence: read-only evidence about the
# cluster, one app pod, the node, alerts or recent changes.
#   evidence.sh <profile> <pod>
#     profile  cluster | pod | node | alerts | changes
#     pod      a pod name in namespace app (profile pod), otherwise "none"
# Output: JSON lines, at most about 4,000 characters per profile (each section is cut
# to its own budget), because SSM returns command output inline and it is published
# as drill evidence after redaction (tools/redact.py).
#
# Never here: env or printenv, Secrets of any kind, "-o yaml" or "describe", the k3s
# configuration files, journalctl without a unit. The gitops workflow checks that.
# Exit codes: 0, or 2 for bad arguments.
# shellcheck source=node/lib.sh
. "$(dirname "$(readlink -f "$0")")/lib.sh"

profile=${1:-}
pod=${2:-none}
# A Kubernetes name (DNS-1123 label): it cannot start with "-", so it is never read as a
# kubectl option.
[[ "$pod" =~ ^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$ ]] || {
  emit error reason "pod must be a DNS-1123 label"
  exit 2
}

cluster() {
  section nodes head 300 kube get nodes --no-headers \
    -o 'custom-columns=NAME:.metadata.name,READY:.status.conditions[?(@.type=="Ready")].status,VERSION:.status.nodeInfo.kubeletVersion'
  section pods head 1300 kube get pods -A --no-headers \
    -o 'custom-columns=NS:.metadata.namespace,NAME:.metadata.name,PHASE:.status.phase,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[*].restartCount'
  section flux head 600 kube get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io -A --no-headers \
    -o 'custom-columns=KIND:.kind,NAME:.metadata.name,READY:.status.conditions[?(@.type=="Ready")].status'
  section warnings tail 900 kube get events -A --field-selector type=Warning --sort-by=.lastTimestamp --no-headers \
    -o 'custom-columns=LAST:.lastTimestamp,NS:.metadata.namespace,OBJECT:.involvedObject.name,REASON:.reason,COUNT:.count'
}

pod_profile() {
  [[ "$pod" != none ]] || {
    emit error reason "profile pod needs a pod name"
    exit 2
  }
  section status head 900 kube -n app get pod "$pod" -o jsonpath='phase={.status.phase} node={.spec.nodeName} started={.status.startTime}{"\n"}{range .status.containerStatuses[*]}{.name} ready={.ready} restarts={.restartCount} state={.state} last={.lastState.terminated.reason}/{.lastState.terminated.exitCode}/{.lastState.terminated.finishedAt}{"\n"}{end}'
  section resources head 400 kube -n app get pod "$pod" -o jsonpath='{range .spec.containers[*]}{.name} requests={.resources.requests} limits={.resources.limits}{"\n"}{end}'
  section events tail 800 kube -n app get events --field-selector "involvedObject.name=$pod" --sort-by=.lastTimestamp --no-headers \
    -o 'custom-columns=LAST:.lastTimestamp,TYPE:.type,REASON:.reason,COUNT:.count'
  section logs tail 800 kube -n app logs "$pod" --all-containers --tail=20
  section previous-logs tail 500 kube -n app logs "$pod" --all-containers --previous --tail=10
}

root_disk() {
  df -hT /
  if mountpoint -q /var/lib/rl-drill; then df -hT /var/lib/rl-drill; fi
}
deleted_open() { lsof -nP +L1 2>/dev/null | head -n 8; }
oom_kills() { dmesg -T | grep -iE "out of memory|oom-kill|killed process" | tail -n 5; }
top_memory() { ps -eo pid,comm,rss --sort=-rss | head -n 10; }
# Offset and status only: the "Reference ID" line names the time server's address.
clock() { chronyc tracking | grep -E "^(System time|Leap status)"; }

node_profile() {
  section load head 100 cat /proc/loadavg
  section memory head 300 free -m
  section disk head 400 root_disk
  section deleted-open-files head 600 deleted_open
  section oom-kills tail 600 oom_kills
  section top-memory head 500 top_memory
  section clock head 300 clock
  section drill-unit head 100 systemctl is-active rl-drill-holder
}

# Active alerts now.
active_alerts() {
  prom alerts | jq -c '.data.alerts[]
    | {alert: .labels.alertname, state, since: .activeAt,
       on: (.labels | del(.alertname, .severity, .prometheus) | to_entries
            | map("\(.key)=\(.value)") | join(","))}'
}

# Every alert's pending and firing intervals in the last 30 minutes, from the ALERTS
# series in 10 s steps (the rules are evaluated every 30 s; gaps up to 30 s are one
# interval): the times come from Prometheus, not from polling.
alert_history() {
  local end start
  end=$(date -u +%s)
  start=$((end - 1800))
  prom "query_range?query=ALERTS&start=$start&end=$end&step=10" | jq -c '
    .data.result[] | .metric as $m | [.values[][0]] as $t
    | {alert: $m.alertname, state: $m.alertstate,
       intervals: (reduce $t[] as $x ([];
         if length > 0 and ($x - .[length - 1][1]) <= 30
         then .[length - 1][1] = $x else . + [[$x, $x]] end)
         | map(map(todate)))}'
}

alerts() {
  section active head 1500 active_alerts
  section history head 1800 alert_history
}

changes() {
  section flux head 900 kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io --no-headers \
    -o 'custom-columns=NAME:.metadata.name,APPLIED:.status.lastAppliedRevision,SINCE:.status.conditions[?(@.type=="Ready")].lastTransitionTime'
  section source head 300 kube -n flux-system get gitrepositories.source.toolkit.fluxcd.io --no-headers \
    -o 'custom-columns=NAME:.metadata.name,REVISION:.status.artifact.revision,FETCHED:.status.artifact.lastUpdateTime'
  section replicasets head 900 kube -n app get replicasets --sort-by=.metadata.creationTimestamp --no-headers \
    -o 'custom-columns=NAME:.metadata.name,CREATED:.metadata.creationTimestamp,DESIRED:.spec.replicas,READY:.status.readyReplicas,IMAGE:.spec.template.spec.containers[0].image'
  section services head 400 kube -n app get services --no-headers \
    -o 'custom-columns=NAME:.metadata.name,PORT:.spec.ports[*].port,TARGET:.spec.ports[*].targetPort'
  section app-events tail 700 kube -n app get events --sort-by=.lastTimestamp --no-headers \
    -o 'custom-columns=LAST:.lastTimestamp,OBJECT:.involvedObject.name,REASON:.reason,COUNT:.count'
}

case "$profile" in
  cluster | pod | node | alerts | changes) ;;
  *)
    emit error reason "unknown profile" profile "$profile"
    exit 2
    ;;
esac

emit start profile "$profile" pod "$pod"
case "$profile" in
  cluster) cluster ;;
  pod) pod_profile ;;
  node) node_profile ;;
  alerts) alerts ;;
  changes) changes ;;
esac
emit end profile "$profile"
