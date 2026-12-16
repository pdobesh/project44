#!/usr/bin/env bash
# Smoke test for the app deployed to a cluster (kind in CI).
# Usage: tools/ci-smoke.sh <expected-version>
# Needs kubectl pointed at the cluster, curl and jq.
set -euo pipefail

EXPECTED_VERSION="${1:?expected version}"
NS=app
PORT=18080
FAILED=0

ok()   { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; FAILED=1; }

echo "== rollout"
kubectl -n "$NS" rollout status deploy/app --timeout=180s
ready=$(kubectl -n "$NS" get deploy app -o jsonpath='{.status.readyReplicas}')
[[ "$ready" == "2" ]] && ok "2 replicas ready" || fail "ready replicas: ${ready:-0}"

echo "== http"
kubectl -n "$NS" port-forward svc/app "$PORT":80 >/dev/null 2>&1 &
PF=$!
trap 'kill $PF 2>/dev/null || true' EXIT
for _ in $(seq 1 30); do curl -fs "http://127.0.0.1:$PORT/health" >/dev/null && break; sleep 1; done

health=$(curl -fs "http://127.0.0.1:$PORT/health" || true)
[[ "$(jq -r .status <<<"$health" 2>/dev/null)" == "ok" ]] && ok "/health ok" || fail "/health: $health"
[[ "$(jq -r .version <<<"$health" 2>/dev/null)" == "$EXPECTED_VERSION" ]] \
  && ok "version $EXPECTED_VERSION" || fail "version: $health"

code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/work?ms=10")
[[ "$code" == "200" ]] && ok "/work 200" || fail "/work: $code"

curl -fs "http://127.0.0.1:$PORT/metrics" | grep -q '^http_requests_total{' \
  && ok "/metrics has http_requests_total" || fail "/metrics"

# Drill hooks are on (deploy/app) and bounded: no size, too big, and over the total cap
# are refused; a small allocation works.
alloc() { curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/debug/alloc?mb=$1"; }
for c in "0 400" "4097 400" "x 400" "1 200"; do
  code=$(alloc "${c% *}")
  [[ "$code" == "${c#* }" ]] && ok "/debug/alloc?mb=${c% *} -> $code" || fail "/debug/alloc?mb=${c% *}: $code, expected ${c#* }"
done

echo "== container hardening"
# The image is distroless (no shell, no coreutils): probe with the app's own Python.
py() { kubectl -n "$NS" exec deploy/app -- /usr/bin/python -c "$1"; }
if kubectl -n "$NS" exec deploy/app -- /bin/sh -c true >/dev/null 2>&1; then
  fail "image has a shell"
else
  ok "no shell in the image"
fi
uid=$(py 'import os; print(os.getuid())')
[[ "$uid" == "10001" ]] && ok "runs as uid 10001" || fail "uid: $uid"
if py 'open("/opt/app/probe", "w")' 2>/dev/null; then
  fail "root filesystem is writable"
else
  ok "root filesystem is read-only"
fi
py 'open("/tmp/probe", "w")' && ok "/tmp is writable" || fail "/tmp not writable"

echo "== pod security admission"
if out=$(kubectl -n "$NS" run psa-probe --image=project44:ci --privileged \
           --dry-run=server -o name 2>&1); then
  fail "privileged pod was admitted: $out"
else
  ok "privileged pod rejected: $(head -c 200 <<<"$out")"
fi

exit "$FAILED"
