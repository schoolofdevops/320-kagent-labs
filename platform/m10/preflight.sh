#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  if [ "${DOCKER_HOST+x}" = x ]; then
    exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
      PYTHONDONTWRITEBYTECODE=1 KIND_EXPERIMENTAL_PROVIDER=docker \
      DOCKER_HOST="$DOCKER_HOST" sh "$0" --clean "$@"
  fi
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 KIND_EXPERIMENTAL_PROVIDER=docker \
    sh "$0" --clean "$@"
fi
shift
fail() { echo "M10 preflight failed: $1" >&2; exit 1; }
[ "$#" -eq 3 ] || fail "provide the M2 work directory, cluster name and kubeconfig"
work=$1
cluster=$2
config=$3
[ -n "$work" ] && [ -n "$cluster" ] && [ -f "$config" ] ||
  fail "restore the M2 work directory, cluster name and kubeconfig"
[ -x "$work/kubectl-ate" ] || fail "missing M5 kubectl-ate plugin in the M2 work directory"
[ "$(command -v kubectl-ate || true)" = "$work/kubectl-ate" ] ||
  fail "put the M2 work directory first on PATH"
for tool in docker kind git node npm python3 kagent kubectl; do
  command -v "$tool" >/dev/null || fail "missing $tool on PATH"
done
context=$(kubectl --kubeconfig "$config" config current-context) ||
  fail "cannot read the context from the supplied kubeconfig"
[ "$context" = "kind-$cluster" ] ||
  fail "kubeconfig context does not match the recorded M2 cluster"
docker version --format '{{.Server.Version}}' >/dev/null ||
  fail "Docker server is unavailable"
(kagent version | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin).get("kagent_version") != "1.0.2")') ||
  fail "kagent CLI must be version 1.0.2"
(kubectl version --client -o json | python3 -c 'import json,sys; sys.exit(json.load(sys.stdin)["clientVersion"]["gitVersion"] != "v1.35.0")') ||
  fail "kubectl client must be version v1.35.0"
(kubectl-ate --version | grep -q '^kubectl-ate version v1.0.0 ') ||
  fail "kubectl-ate must be version v1.0.0"
kind get clusters | grep -Fx "$cluster" >/dev/null ||
  fail "recorded M2 cluster was not found in kind"
kubectl --kubeconfig "$config" --context "$context" \
  wait --for=condition=Ready nodes --all --timeout=5s >/dev/null ||
  fail "cluster nodes are not ready"
kubectl --kubeconfig "$config" --context "$context" get nodes ||
  fail "cannot read nodes in the dedicated cluster"
echo "M10 preflight passed"
