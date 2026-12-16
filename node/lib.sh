# shellcheck shell=bash
# Shared by drill.sh, evidence.sh and the drill steps in drills/. Sourced, never run.
#
# On the node everything is installed read-only for others under /opt/rl (root:root)
# by user_data, from the commit the session started at. SSM Run Command runs the
# scripts as root, with fixed parameters (allowedValues / allowedPattern in the SSM
# documents), and returns their stdout inline: JSON lines, a few thousand characters.

set -euo pipefail
export LC_ALL=C
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
K=(k3s kubectl)

RL_HERE=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
RL_DRILLS=$(readlink -f "$RL_HERE/../drills")
export RL_HERE RL_DRILLS

# UTC with milliseconds: the one clock every record uses (chrony, Amazon Time Sync).
ts() { date -u +%FT%T.%3NZ; }

# emit <event> [key value]...: one JSON object per line, {"ts", "event", key: value...}.
emit() {
  local event=$1 i=0 filter='{ts: $ts, event: $event}'
  shift
  local args=(--arg ts "$(ts)" --arg event "$event")
  while (($# >= 2)); do
    args+=(--arg "k$i" "$1" --arg "v$i" "$2")
    filter+=" + {(\$k$i): \$v$i}"
    shift 2
    i=$((i + 1))
  done
  jq -nc "${args[@]}" "$filter"
}

# section <name> <head|tail> <max bytes> <command...>: run a read-only command, keep
# the first or last bytes of its output (stdout and stderr), emit it with its exit code.
# A failing command is reported, not fatal.
section() {
  local name=$1 end=$2 max=$3 out rc=0
  shift 3
  out=$("$@" 2>&1) || rc=$?
  if ((${#out} > max)); then
    if [[ $end == head ]]; then out="${out:0:max}"$'\n[cut]'; else out='[cut]'$'\n'"${out: -max}"; fi
  fi
  emit section name "$name" rc "$rc" text "$out"
}

kube() { "${K[@]}" "$@"; }

# Prometheus HTTP API through the API server's service proxy (nothing is exposed).
prom() { kube get --raw "/api/v1/namespaces/monitoring/services/http:kps-prometheus:9090/proxy/api/v1/$1"; }

# prom_query <PromQL>: one line per series, "label=value,... value".
prom_query() {
  local q
  q=$(jq -rn --arg q "$1" '$q | @uri')
  prom "query?query=$q" | jq -r '.data.result[]
    | "\(.metric | to_entries | map("\(.key)=\(.value)") | join(",")) \(.value[1])"'
}

# State a drill keeps between its steps (root only, gone after a reboot).
RL_STATE=/run/rl-drill
[[ -w /run ]] || RL_STATE="${TMPDIR:-/tmp}/rl-drill"
export RL_STATE

# What the drills create, so that every step and health() agree on the names.
DISK_IMG=/var/lib/rl-drill.img
DISK_MNT=/var/lib/rl-drill
DISK_UNIT=rl-drill-holder
OOM_POD=rl-oom-injector

# The app Service's target port in git (deploy/app/service.yaml).
SERVICE_TARGET_PORT=http

service_target_port() {
  kube -n app get service app -o jsonpath='{.spec.ports[?(@.name=="http")].targetPort}'
}

# "true" while the bad-release drill holds Flux's Kustomization "app" suspended.
app_suspended() {
  local s
  s=$(kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io app -o jsonpath='{.spec.suspend}')
  echo "${s:-false}"
}

# health: one record saying whether the node and the cluster are back to normal and no
# drill left anything behind. ok=true is what verify must show after cleanup.
health() {
  local nodes app loadgen ks name suspended ready port flux_bad=() left=() ok=true
  nodes=$(kube get nodes -o jsonpath='{range .items[*]}{.status.conditions[?(@.type=="Ready")].status}{" "}{end}' 2>/dev/null || true)
  app=$(kube -n app get deploy app -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || true)
  loadgen=$(kube -n app get deploy loadgen -o jsonpath='{.status.readyReplicas}/{.spec.replicas}' 2>/dev/null || true)
  ks=$(kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io \
    -o jsonpath='{range .items[*]}{.metadata.name};{.spec.suspend};{.status.conditions[?(@.type=="Ready")].status}{"\n"}{end}' 2>/dev/null || true)
  # ";" separates the fields: an unset .spec.suspend is an empty field, not a gap.
  while IFS=';' read -r name suspended ready; do
    [[ -z "$name" || "$suspended" == true ]] && continue
    [[ "$ready" == True ]] || flux_bad+=("$name")
  done <<<"$ks"

  mountpoint -q "$DISK_MNT" && left+=(disk-mount)
  [[ -e "$DISK_IMG" ]] && left+=(disk-image)
  systemctl is-active --quiet "$DISK_UNIT" 2>/dev/null && left+=(disk-holder)
  kube -n app get pod "$OOM_POD" -o name >/dev/null 2>&1 && left+=(oom-injector)
  port=$(service_target_port 2>/dev/null || true)
  [[ "$port" == "$SERVICE_TARGET_PORT" ]] || left+=("service-target-port=$port")
  [[ "$(app_suspended 2>/dev/null || true)" == true ]] && left+=(flux-app-suspended)

  [[ -n "$nodes" && ! "$nodes" =~ (^|\ )(False|Unknown) ]] || ok=false
  [[ -n "${app%/*}" && "${app%/*}" == "${app#*/}" ]] || ok=false
  [[ -n "${loadgen%/*}" && "${loadgen%/*}" == "${loadgen#*/}" ]] || ok=false
  ((${#flux_bad[@]} == 0 && ${#left[@]} == 0)) || ok=false
  emit health ok "$ok" nodes_ready "${nodes% }" app_ready "$app" loadgen_ready "$loadgen" \
    flux_not_ready "${flux_bad[*]:-none}" leftovers "${left[*]:-none}"
}
