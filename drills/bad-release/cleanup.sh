#!/bin/bash
# bad-release, cleanup: resume Flux's Kustomization "app" and ask it to reconcile now.
# Flux puts the Service back as git has it: that is the fix, not a kubectl change.
# Waits up to 5 minutes for it. Anything already gone is skipped.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

was_broken=false
[[ "$(service_target_port || true)" != "$SERVICE_TARGET_PORT" ]] && was_broken=true
kube -n flux-system patch kustomizations.kustomize.toolkit.fluxcd.io app --type=merge \
  --field-manager=rl-drill -p '{"spec":{"suspend":null}}' >/dev/null
kube -n flux-system annotate --overwrite kustomizations.kustomize.toolkit.fluxcd.io app \
  "reconcile.fluxcd.io/requestedAt=$(ts)" >/dev/null

port=
waited=0
for _ in $(seq 1 100); do
  port=$(service_target_port || true)
  [[ "$port" == "$SERVICE_TARGET_PORT" ]] && break
  sleep 3
  waited=$((waited + 3))
done
if [[ "$port" != "$SERVICE_TARGET_PORT" ]]; then
  emit error reason "Flux has not restored the Service within 5 minutes" target_port "$port"
  section app-kustomization head 400 kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io app --no-headers \
    -o custom-columns='NAME:.metadata.name,SUSPENDED:.spec.suspend,READY:.status.conditions[?(@.type=="Ready")].status,MESSAGE:.status.conditions[?(@.type=="Ready")].message'
  exit 1
fi
if [[ "$was_broken" == true ]]; then
  # Flux restored git's state: this record's ts is the drill's t_mitigated.
  emit mitigated drill bad-release target_port "$port" waited_s "$waited"
fi
emit cleaned drill bad-release target_port "$port" flux_app_suspended "$(app_suspended)"
