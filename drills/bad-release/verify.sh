#!/bin/bash
# bad-release, verify (read-only): where the Service points, whether Flux is suspended,
# the endpoints behind it, what loadgen sees and whether Prometheus can scrape the app,
# then the health.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

port=$(service_target_port || true)
broken=true
[[ "$port" == "$SERVICE_TARGET_PORT" ]] && broken=false
emit state drill bad-release target_port "$port" broken "$broken" flux_app_suspended "$(app_suspended || true)"

section endpoints head 400 kube -n app get endpointslices -l kubernetes.io/service-name=app \
  -o jsonpath='{range .items[*]}ports={range .ports[*]}{.name}:{.port} {end}ready={range .endpoints[*]}{.conditions.ready} {end}{"\n"}{end}'
section applied head 300 kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io app --no-headers \
  -o custom-columns='NAME:.metadata.name,APPLIED:.status.lastAppliedRevision,READY:.status.conditions[?(@.type=="Ready")].status'
section loadgen-2m head 300 prom_query 'sum by (code) (increase(loadgen_requests_total[2m]))'
# By pod, without the instance label (pod IPs stay out of the evidence).
section app-targets-up head 300 prom_query 'sum by (pod) (up{namespace="app", job="app"})'
health
