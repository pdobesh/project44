#!/bin/bash
# Entry point of the SSM document <project>-rl-evidence: read-only evidence about the
# cluster, one app pod, the node, alerts, recent changes or the database backup.
#   evidence.sh <profile> <pod>
#     profile  cluster | pod | node | alerts | changes | backup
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
# backup_bucket, mask, tail_masked and the backup constants (profile backup).
# shellcheck source=node/backup-lib.sh
. "$RL_HERE/backup-lib.sh"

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

# Profile backup: is the backup running, and how fresh is it? Everything printed is
# masked (the S3 error text can quote the bucket, the account or the node), and only
# object keys are listed: never the bucket name, never object contents.
backup_timer() {
  systemctl is-active rl-backup.timer || true
  systemctl show rl-backup.timer --no-pager --property=ActiveState,SubState,NextElapseUSecRealtime,LastTriggerUSec
  systemctl show rl-backup.service --no-pager --property=ActiveState,Result,ExecMainStatus
}

# The last 20 lines of the run log, one line each: "<time> <event> key=value...". The
# log is masked when it is written (backup-lib.sh); a line that is not JSON is skipped.
backup_runlog() {
  [[ -r "$BACKUP_RUNLOG" ]] || {
    echo "no run log yet"
    return 0
  }
  tail -n 20 -- "$BACKUP_RUNLOG" | jq -R -r 'fromjson?
    | [.ts[0:19], .event]
      + (del(.ts, .event) | to_entries
         | map("\(.key)=\(.value | tostring | sub("^postgres/app/"; ""))"))
    | join(" ")' | mask
}

# The newest 5 objects under postgres/app/: key, size, LastModified.
backup_objects() {
  local bucket err out rc=0
  err=$(mktemp)
  if ! bucket=$(backup_bucket 2>"$err"); then
    echo "identity failed: $(tail_masked "$err")"
    rm -f -- "$err"
    return 1
  fi
  # Sorted here, not in --query: with --output text the query runs on each page of 1,000
  # objects, and a week of backups is about 4,000 objects. LastModified is ISO 8601 in UTC,
  # so a plain sort on the third column orders it.
  out=$(aws s3api list-objects-v2 --bucket "$bucket" --prefix "$BACKUP_PREFIX" \
    --query 'Contents[].[Key, Size, LastModified]' \
    --output text 2>"$err" | sort -t$'\t' -k3,3 | tail -n 5) || rc=$?
  if ((rc != 0)); then
    echo "list failed: $(tail_masked "$err")"
    rm -f -- "$err"
    return "$rc"
  fi
  rm -f -- "$err"
  [[ "$out" == "None" ]] && out=""  # no Contents at all: the CLI prints None
  if [[ -n "$out" ]]; then
    printf '%s\n' "$out" | mask
  else
    echo "no objects under $BACKUP_PREFIX"
  fi
}

# The three metrics the node writes after a successful backup (what BackupTooOld reads).
backup_metrics() {
  grep -E '^rl_backup_(last_success_timestamp_seconds|last_size_bytes|last_duration_seconds) ' \
    "$TEXTFILE_DIR/rl_backup.prom" || echo "(no rl_backup_* metric lines)"
}

backup_profile() {
  section timer head 450 backup_timer
  section run-log tail 1500 backup_runlog
  section objects head 700 backup_objects
  section metrics head 450 backup_metrics
}

case "$profile" in
  cluster | pod | node | alerts | changes | backup) ;;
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
  backup) backup_profile ;;
esac
emit end profile "$profile"
