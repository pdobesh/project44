#!/usr/bin/env bash
# Installs Flux from deploy/flux-system of a checkout and hands the cluster over to it.
# Used by the node's user_data (first boot) and by CI (kind). After this, everything in
# the cluster comes from git: no further kubectl.
#
#   tools/flux-install.sh <repo-root>
#
# KUBECTL may name the client (the node uses "k3s kubectl").
set -euo pipefail

ROOT="${1:?usage: flux-install.sh <repo-root>}"
KUBECTL="${KUBECTL:-kubectl}"
DIR="$ROOT/deploy/flux-system"

k() { $KUBECTL "$@"; }

OUT=$(mktemp)
trap 'rm -f "$OUT"' EXIT
k kustomize "$DIR" > "$OUT"

# The rendered set (controllers pinned by digest from the start). The first apply
# creates the CRDs; the GitRepository and Kustomizations in the same set fail until
# the CRDs are established, so the set is applied a second time.
k apply --server-side --force-conflicts -f "$OUT" || true
k wait --for=condition=Established --timeout=120s \
  crd/gitrepositories.source.toolkit.fluxcd.io crd/kustomizations.kustomize.toolkit.fluxcd.io
k apply --server-side --force-conflicts -f "$OUT"

k -n flux-system rollout status deploy/source-controller --timeout=300s
k -n flux-system rollout status deploy/kustomize-controller --timeout=300s
k -n flux-system rollout status deploy/helm-controller --timeout=300s
echo "flux installed; syncing $(k -n flux-system get gitrepository project44 -o jsonpath='{.spec.url}')"
