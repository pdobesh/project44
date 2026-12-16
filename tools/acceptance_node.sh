#!/bin/bash
# Acceptance measurements on the node (docs/acceptance.md). Read-only: it never
# changes the cluster. The owner runs it through Session Manager:
#   tools/acceptance_node.sh NEW_DIGEST OLD_DIGEST
# It then waits for the deployment to reach NEW_DIGEST (the digest bump PR merged),
# then OLD_DIGEST (its git revert merged), and logs UTC times of each step.
# Meanwhile it checks that a tag-only pod is rejected (server-side dry run).
# No -e: the wait loops expect commands that fail until the cluster gets there.
set -uo pipefail
NEW=${1:?new digest}
OLD=${2:?old digest}
for d in "$NEW" "$OLD"; do
  [[ $d =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "not a digest (sha256:<64 hex>): $d" >&2; exit 2; }
done
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
K=(k3s kubectl)
WAIT_S=${WAIT_S:-1800}

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*"; }
src() { "${K[@]}" -n flux-system get gitrepository project44 -o jsonpath='{.status.artifact.revision}'; }
applied() { "${K[@]}" -n flux-system get kustomization app -o jsonpath='{.status.lastAppliedRevision}'; }
dep() {
  "${K[@]}" -n app get deploy app -o jsonpath='{.spec.template.spec.containers[0].image} {.metadata.generation} {.status.observedGeneration} {.status.replicas} {.status.updatedReplicas} {.status.readyReplicas}'
}
pods_on() { # number of app pods, and how many of them run digest $1 and are ready
  "${K[@]}" -n app get pods -l app.kubernetes.io/name=app \
    -o jsonpath='{range .items[*]}{.status.containerStatuses[0].imageID} {.status.containerStatuses[0].ready}{"\n"}{end}' |
    awk -v d="$1" 'NF { n++; if (index($1, d) && $2 == "true") ok++ } END { print n+0, ok+0 }'
}

wait_for() { # $1 = digest, $2 = name
  local d=$1 name=$2 deadline=$(( $(date +%s) + WAIT_S ))
  local src0 app0 s_src="" s_app="" s_spec="" s_ready="" r a img gen obs rep upd rdy n ok
  src0=$(src); app0=$(applied)
  log "$name: waiting for $d (source now $src0)"
  while :; do
    if (( $(date +%s) > deadline )); then log "$name: TIMEOUT"; return 1; fi
    r=$(src); a=$(applied)
    [[ -z $s_src && $r != "$src0" ]] && { s_src=1; log "$name: source-controller fetched $r"; }
    [[ -z $s_app && $a != "$app0" ]] && { s_app=1; log "$name: kustomize-controller applied $a"; }
    read -r img gen obs rep upd rdy <<<"$(dep)"
    [[ -z $s_spec && ${img##*@} == "$d" ]] && { s_spec=1; log "$name: deployment spec has $d"; }
    if [[ -n $s_spec && -z $s_ready && $gen == "$obs" && $rep == 2 && $upd == 2 && $rdy == 2 ]]; then
      s_ready=1; log "$name: rollout complete, 2/2 updated replicas ready"
    fi
    if [[ -n $s_ready ]]; then
      read -r n ok <<<"$(pods_on "$d")"
      if [[ $n == 2 && $ok == 2 ]]; then log "$name: only the 2 new pods are left, both ready"; return 0; fi
    fi
    sleep 2
  done
}

log "node $(hostname), k3s $(k3s --version | head -1 | awk '{print $3}')"
log "clock: $(chronyc tracking 2>/dev/null | grep -E '^(Reference ID|System time)' | tr -s ' ' | paste -sd ';')"
"${K[@]}" -n flux-system get gitrepository,kustomization --no-headers 2>&1 | sed 's/^/  /'
log "app image now: $("${K[@]}" -n app get deploy app -o jsonpath='{.spec.template.spec.containers[0].image}')"

# A pod that meets Pod Security "restricted", so only the image reference is wrong.
log "tag-only pod, server-side dry run in namespace app:"
cat <<'EOF' | "${K[@]}" create --dry-run=server -f - 2>&1 | sed 's/^/  /'
{"apiVersion":"v1","kind":"Pod","metadata":{"name":"tag-only","namespace":"app"},
 "spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":10001,"seccompProfile":{"type":"RuntimeDefault"}},
 "containers":[{"name":"c","image":"ghcr.io/pdobesh/project44:latest","securityContext":{
   "allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}
EOF

wait_for "$NEW" bump && wait_for "$OLD" revert
rc=$?
"${K[@]}" -n flux-system get gitrepository,kustomization --no-headers 2>&1 | sed 's/^/  /'
"${K[@]}" -n app get pods -o wide --no-headers 2>&1 | sed 's/^/  /'
log "done rc=$rc"
exit $rc
