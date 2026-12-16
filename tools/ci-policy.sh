#!/usr/bin/env bash
# Tests the digest-only ValidatingAdmissionPolicy (deploy/policy) in a cluster (kind in CI).
# Uses server-side dry runs: admission runs in full, nothing is created or pulled.
# Writes the rejection message to $1 (optional) so it can be kept as evidence.
set -euo pipefail

OUT="${1:-/dev/null}"
NS=policy-test
DIGEST_IMAGE="ghcr.io/example/app@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
TAG_IMAGE="ghcr.io/example/app:1.0"
FAILED=0

ok()   { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAILED=1; }

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace "$NS" policy/digest-only=true --overwrite >/dev/null

# A new policy takes a moment to be loaded by the API server: wait until it rejects.
for _ in $(seq 1 30); do
  if ! kubectl -n "$NS" run probe --image="$TAG_IMAGE" --dry-run=server -o name >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

echo "== labelled namespace"
if out=$(kubectl -n "$NS" run tag-only --image="$TAG_IMAGE" --dry-run=server -o name 2>&1); then
  fail "tag-only pod admitted: $out"
else
  if grep -q "must be pinned by digest" <<<"$out"; then
    ok "tag-only pod rejected by the policy"
    echo "$out" | tee "$OUT"
  else
    fail "tag-only pod rejected, but not by the policy: $out"
  fi
fi

if out=$(kubectl -n "$NS" run by-digest --image="$DIGEST_IMAGE" --dry-run=server -o name 2>&1); then
  ok "digest-pinned pod admitted"
else
  fail "digest-pinned pod rejected: $out"
fi

if out=$(kubectl -n "$NS" run short-digest --image="ghcr.io/example/app@sha256:abc" --dry-run=server -o name 2>&1); then
  fail "malformed digest admitted: $out"
else
  ok "malformed digest rejected"
fi

# An init container must be pinned too.
pod=$(cat <<EOF
apiVersion: v1
kind: Pod
metadata: {name: init-tag, namespace: $NS}
spec:
  initContainers: [{name: init, image: "$TAG_IMAGE"}]
  containers: [{name: app, image: "$DIGEST_IMAGE"}]
EOF
)
if kubectl apply --dry-run=server -f - <<<"$pod" >/dev/null 2>&1; then
  fail "pod with a tag-only init container admitted"
else
  ok "pod with a tag-only init container rejected"
fi

echo "== unlabelled namespace (system pods must keep working)"
if out=$(kubectl -n default run tag-only --image="$TAG_IMAGE" --dry-run=server -o name 2>&1); then
  ok "tag-only pod admitted outside labelled namespaces"
else
  fail "tag-only pod rejected in an unlabelled namespace: $out"
fi

exit "$FAILED"
