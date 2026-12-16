#!/bin/bash
# bad-release, inject: a bad change reaches the cluster. The app Service's targetPort
# becomes 8081, where nothing listens: the Service keeps its endpoints, but every
# connection is refused (loadgen errors, the app's scrape target down).
#
# The same change as a pull request (broken.patch) is stopped by the required "flux"
# check, so the drill applies it on the node, as drift: Flux's Kustomization "app" is
# suspended first, otherwise it would put git's state back at its next reconcile.
# cleanup resumes it, and Flux restoring git is the fix.
# shellcheck source=node/lib.sh
. "${RL_HERE:?run through node/drill.sh}/lib.sh"

if [[ "$(app_suspended)" == true || "$(service_target_port || true)" != "$SERVICE_TARGET_PORT" ]]; then
  emit error reason "already injected: run cleanup first"
  exit 1
fi
name=$(kube -n app get service app -o jsonpath='{.spec.ports[0].name}')
if [[ "$name" != http ]]; then
  emit error reason "unexpected Service ports" first_port "$name"
  exit 1
fi
revision=$(kube -n flux-system get kustomizations.kustomize.toolkit.fluxcd.io app -o jsonpath='{.status.lastAppliedRevision}')
emit inject_start drill bad-release applied_revision "$revision"

# Field manager "rl-drill": Flux takes over fields owned by kubectl's own managers, and
# the self-managing Kustomization flux-system could then clear "suspend" mid-drill.
kube -n flux-system patch kustomizations.kustomize.toolkit.fluxcd.io app --type=merge \
  --field-manager=rl-drill -p '{"spec":{"suspend":true}}' >/dev/null
kube -n app patch service app --type=json --field-manager=rl-drill \
  -p '[{"op":"replace","path":"/spec/ports/0/targetPort","value":8081}]' >/dev/null

# From here every connection through the Service is refused: t_inject.
emit injected drill bad-release target_port "$(service_target_port)" flux_app_suspended "$(app_suspended)"
