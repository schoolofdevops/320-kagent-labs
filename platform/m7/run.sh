#!/usr/bin/env bash
set -Eeuo pipefail
if [[ ( $# != 3 && $# != 4 ) || "${3:-}" != disposable || "${2:-}" != kind-* || ! -f "${1:-}" || ( $# == 4 && "$4" != recover ) ]]; then
  echo "Usage: run.sh KUBECONFIG kind-CLUSTER disposable [recover]" >&2
  exit 2
fi
config=$1 context=$2 cluster=${2#kind-} mode=${4:-run}
dir=$(cd "$(dirname "$0")" && pwd)
: "${AGENTHUB_EVIDENCE_DIR:?Set AGENTHUB_EVIDENCE_DIR to a new private directory}"
umask 077
[[ -d "$AGENTHUB_EVIDENCE_DIR" && ! -L "$AGENTHUB_EVIDENCE_DIR" && -O "$AGENTHUB_EVIDENCE_DIR" ]] || { echo "Evidence directory must exist and be owned by you" >&2; exit 1; }
chmod 700 "$AGENTHUB_EVIDENCE_DIR"
out=$(cd "$AGENTHUB_EVIDENCE_DIR" && pwd)
K=(kubectl --kubeconfig "$config" --context "$context" -n kagent)
port=${M7_PORT:-18087}
[[ "$port" =~ ^[0-9]+$ && "$port" -ge 1024 && "$port" -le 65535 ]] || exit 2
A=(kagent --api-url "http://127.0.0.1:$port" --gateway-url "http://127.0.0.1:$port" -n kagent -o json)
kind get clusters | grep -Fx -- "$cluster" >/dev/null
server=$(kubectl --kubeconfig "$config" --context "$context" config view --minify -o jsonpath='{.clusters[0].cluster.server}')
actual=$(kubectl --kubeconfig <(kind get kubeconfig --name "$cluster") config view --minify -o jsonpath='{.clusters[0].cluster.server}')
[[ -n "$server" && "$server" == "$actual" ]] || { echo "Kubeconfig does not match local kind cluster" >&2; exit 1; }
uid=$("${K[@]}" get namespace kube-system -o jsonpath='{.metadata.uid}')
[[ -n "$uid" ]] || exit 1
if [[ -z "${M7_MUTEX_FD:-}" ]]; then exec python3 "$dir/mutex.py" "$uid" "$0" "$@"; fi
python3 "$dir/mutex.py" --verify "$uid" "$M7_MUTEX_FD"
objects=(agent/m7-reviewer agent/m7-readiness harness/m7-reviewer harness/m7-readiness)
pf='' lock=0
if [[ "$mode" == run ]]; then
  [[ -z "$(ls -A "$out")" ]] || { echo "Evidence directory must be empty" >&2; exit 1; }
  python3 "$dir/bounded.py" 30 kubectl ate get actor -A --kubeconfig "$config" --context "$context" >/dev/null || { echo "Preflight actor inventory failed or timed out" >&2; exit 1; }
  python3 "$dir/bounded.py" 30 kubectl ate get actor-template -A --kubeconfig "$config" --context "$context" >/dev/null || { echo "Preflight actor-template inventory failed or timed out" >&2; exit 1; }
  for obj in "${objects[@]}"; do
    found=$("${K[@]}" get "$obj" --ignore-not-found -o name) || exit 1
    [[ -z "$found" ]] || { echo "Refusing existing $obj" >&2; exit 1; }
  done
  names=$(docker ps -a --filter name=^/m7-registry$ --format '{{.Names}}' </dev/null) || exit 1
  [[ -z "$names" ]] || { echo "Refusing existing m7-registry" >&2; exit 1; }
  token=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
  jq -n --arg context "$context" --arg server "$server" --arg uid "$uid" --arg token "$token" '{context:$context,server:$server,uid:$uid,token:$token}' > "$out/target.json"
  "${K[@]}" create configmap m7-run-lock --from-literal=token="$token" >/dev/null
  lock=1
else
  jq -e --arg c "$context" --arg s "$server" --arg u "$uid" '.context==$c and .server==$s and .uid==$u and (.token|test("^[a-f0-9]{32}$"))' "$out/target.json" >/dev/null
  token=$(jq -er .token "$out/target.json")
  current=$("${K[@]}" get configmap m7-run-lock -o jsonpath='{.data.token}')
  [[ "$current" == "$token" ]] || { echo "Lock does not match evidence" >&2; exit 1; }
  lock=1
fi
forward() {
  if [[ -n "$pf" ]] && kill -0 "$pf" 2>/dev/null; then return 0; fi
  "${K[@]}" port-forward --address 127.0.0.1 service/kagent-controller "$port:8083" > "$out/forward.log" 2>&1 & pf=$!
  for i in {1..30}; do
    grep -q "Forwarding from 127.0.0.1:$port" "$out/forward.log" && kill -0 "$pf" && return 0
    kill -0 "$pf" 2>/dev/null || return 1
    sleep 1
  done
  return 1
}
cleanup() {
  result=$?
  trap - EXIT INT TERM
  set +e
  failed=0
  if [[ -e "$out/session-requested" ]]; then
    id=$(jq -er '.session | select(.creator=="admin@kagent.dev" and .agent.ref.name=="m7-reviewer" and .agent.ref.namespace=="kagent") | .id | select(type=="string" and test("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"))' "$out/session.json" 2>/dev/null)
    if [[ -z "$id" ]]; then
      echo "Session creation outcome unknown; retain lock and investigate request in $out" >&2; failed=1
    else
      forward || failed=1
      if [[ "$failed" == 0 ]]; then
        if ! jq -e --arg id "$id" '.session.id==$id and .session.state=="RUNTIME_STATE_DELETED"' "$out/deleted.json" >/dev/null 2>&1; then
          if python3 "$dir/bounded.py" 30 "${A[@]}" agent session delete "$id" > "$out/deleted.json" 2> "$out/delete-error.txt"; then
            jq -e --arg id "$id" '.session.id==$id and .session.state=="RUNTIME_STATE_DELETED"' "$out/deleted.json" >/dev/null || { echo "Session delete returned an invalid receipt" >&2; failed=1; }
          else
            status=$?
            if [[ "$status" == 124 ]] || ! grep -q 'code = NotFound' "$out/delete-error.txt"; then
              echo "Session deletion failed or timed out; see $out/delete-error.txt" >&2; failed=1
            fi
          fi
        fi
        if [[ "$failed" == 0 ]]; then
          if python3 "$dir/bounded.py" 30 "${A[@]}" agent session get "$id" > "$out/notfound.txt" 2>&1; then
            echo "Session confirmation still found the Session" >&2; failed=1
          else
            status=$?
            if [[ "$status" == 124 ]] || ! grep -q 'code = NotFound' "$out/notfound.txt"; then
              echo "Session deletion confirmation failed or timed out; see $out/notfound.txt" >&2; failed=1
            fi
          fi
          if [[ "$failed" == 0 ]] && ! jq -e --arg id "$id" '.session.id==$id and .session.state=="RUNTIME_STATE_DELETED"' "$out/deleted.json" >/dev/null 2>&1; then
            jq -n --arg id "$id" '{id:$id,reason:"delete-and-read-notfound"}' > "$out/reconciled.json"
          fi
        fi
      fi
    fi
  fi
  if [[ "$failed" == 0 && -e "$out/objects-requested" ]]; then
    for obj in "${objects[@]}"; do
      objjson=$("${K[@]}" get "$obj" --ignore-not-found -o json --request-timeout=10s) || { echo "Cleanup read failed for $obj" >&2; failed=1; break; }
      if [[ -n "$objjson" ]]; then
        jq -e --arg t "$token" '.metadata.labels["m7-run"]==$t' <<<"$objjson" >/dev/null || { failed=1; break; }
        "${K[@]}" delete "$obj" --wait=true --timeout=60s --request-timeout=10s || { echo "Cleanup delete failed or timed out for $obj" >&2; failed=1; break; }
      fi
    done
    for obj in "${objects[@]}"; do
      remaining=$("${K[@]}" get "$obj" --ignore-not-found -o name --request-timeout=10s) || { echo "Cleanup confirmation failed for $obj" >&2; failed=1; break; }
      [[ -z "$remaining" ]] || failed=1
    done
    if [[ "$failed" == 0 ]]; then
      bash "$dir/wait-reset.sh" "$config" "$context" "${id:-}" > "$out/substrate-reset.txt" || failed=1
    fi
  fi
  if [[ "$failed" == 0 && -e "$out/registry-requested" ]]; then
    reg=$(docker ps -a --filter name=^/m7-registry$ --format '{{.ID}}') || failed=1
    if [[ -n "$reg" ]]; then
      owner=$(docker inspect "$reg" --format '{{index .Config.Labels "m7-run"}}') || failed=1
      if [[ "$owner" == "$token" ]]; then docker rm -f "$reg" >/dev/null || failed=1; else failed=1; fi
    fi
  fi
  [[ -z "$pf" ]] || kill "$pf" 2>/dev/null || true
  if [[ "$failed" == 0 && "$lock" == 1 ]]; then
    current=$("${K[@]}" get configmap m7-run-lock -o jsonpath='{.data.token}' --request-timeout=10s) || { echo "Cleanup lock read failed" >&2; failed=1; }
    if [[ "$current" == "$token" ]]; then "${K[@]}" delete configmap m7-run-lock --wait=true --timeout=60s --request-timeout=10s >/dev/null || { echo "Cleanup lock deletion failed or timed out; check lock before recovery" >&2; failed=1; }; else failed=1; fi
  fi
  if [[ "$failed" != 0 ]]; then echo "CLEANUP FAILED: retain evidence and lock; run recover on the same target" >&2; exit 1; fi
  echo "M7 cleanup verified" > "$out/cleanup.txt"
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
[[ "$mode" == run ]] || exit 0
python3 "$dir/reviewer.py" < "$dir/case.json" | tee "$out/local.json"
git clone --depth 1 --branch v1.0.2 --filter=blob:none --sparse https://github.com/kagent-dev/kagent.git "$out/upstream" </dev/null
git -C "$out/upstream" sparse-checkout set python </dev/null
[[ "$(git -C "$out/upstream" rev-parse HEAD </dev/null)" == f718be28e078327d30153460bdda8457232daa05 ]] || { echo "Unexpected upstream commit" >&2; exit 1; }
mkdir "$out/upstream/python/m7"
cp "$dir/adapter.py" "$dir/reviewer.py" "$out/upstream/python/m7/"
image="m7-release-reviewer:$token"
docker build -f "$dir/Dockerfile" -t "$image" "$out/upstream/python" </dev/null
touch "$out/registry-requested"
docker run -d --name m7-registry --network kind --label "m7-run=$token" registry:2 </dev/null > "$out/registry-id"
ip=$(docker inspect m7-registry --format '{{(index .NetworkSettings.Networks "kind").IPAddress}}' </dev/null)
python3 -c 'import ipaddress, sys
try:
    ip = ipaddress.IPv4Address(sys.argv[1])
    if not any(ip in ipaddress.IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        sys.exit(1)
except ValueError:
    sys.exit(1)' "$ip" || { echo "Unexpected registry network address" >&2; exit 1; }
docker inspect m7-registry --format '{{json .HostConfig.PortBindings}}' </dev/null | grep -Fx '{}' >/dev/null
docker save "$image" </dev/null | docker run --rm -i --network kind quay.io/skopeo/stable:latest copy --dest-tls-verify=false docker-archive:/dev/stdin "docker://$ip:5000/m7/reviewer:lab"
digest=$(docker run --rm --network kind quay.io/skopeo/stable:latest inspect --tls-verify=false "docker://$ip:5000/m7/reviewer:lab" --format '{{.Digest}}' </dev/null)
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
ref="$ip:5000/m7/reviewer@$digest"
printf '%s\n' "$ref" > "$out/image.txt"
touch "$out/objects-requested"
python3 - "$dir/runtime.yaml" "$ref" <<'PY' | "${K[@]}" create --dry-run=client -f - -o json | jq -s --arg t "$token" '{apiVersion:"v1",kind:"List",items:map(.metadata.labels = ((.metadata.labels // {}) + {"m7-run":$t}))}' | "${K[@]}" create -f -
import sys
print(open(sys.argv[1]).read().replace("IMAGE_REPLACE", sys.argv[2]))
PY
"${K[@]}" wait --for=condition=Ready agent/m7-reviewer --timeout=240s
forward
touch "$out/session-requested"
"${A[@]}" agent session create --agent m7-reviewer --request-id "m7-$token" > "$out/session.json"
id=$(jq -er '.session.id' "$out/session.json")
"${A[@]}" agent invoke --session "$id" --task "$(cat "$dir/case.json")" > "$out/invoke.json"
task=$(jq -er '.task.id' "$out/invoke.json")
jq -n --arg id "$task" '{jsonrpc:"2.0",id:1,method:"GetTask",params:{id:$id}}' | curl -fsS --max-time 30 "http://127.0.0.1:$port/agents/kagent/m7-reviewer" -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' -H 'X-User-Id: admin@kagent.dev' -d @- > "$out/get.json" || { echo "GetTask failed or timed out" >&2; exit 1; }
cat "$out/invoke.json"
cat "$out/get.json"
date -u '+%Y-%m-%dT%H:%M:%SZ' > "$out/readiness-boundary.txt"
python3 - "$dir/runtime.yaml" "$ref" <<'PY' | "${K[@]}" create --dry-run=client -f - -o json | jq -s --arg t "$token" '{apiVersion:"v1",kind:"List",items:map(.metadata.labels = ((.metadata.labels // {}) + {"m7-run":$t}))}' | "${K[@]}" create -f -
import sys
s = open(sys.argv[1]).read().replace("m7-reviewer", "m7-readiness").replace("IMAGE_REPLACE", sys.argv[2])
print(s.replace('["/app/.venv/bin/python", "/app/m7/adapter.py"]', '["/app/.venv/bin/python", "-m", "http.server", "8080"]'))
PY
if "${K[@]}" wait --for=condition=Ready agent/m7-readiness --timeout=75s; then echo "Broken copy unexpectedly Ready" >&2; exit 1; fi
"${K[@]}" get agent m7-readiness -o json > "$out/broken.json"
jq -e 'any(.status.conditions[]; .type=="Ready" and .status=="False")' "$out/broken.json" >/dev/null
revision=$(jq -er '.status.desiredRevision | select(test("^[0-9a-f]{64}$"))' "$out/broken.json")
boundary=$(cat "$out/readiness-boundary.txt")
"${K[@]}" logs deploy/kagent-default --since-time="$boundary" | python3 "$dir/probe.py" "m7-readiness-${revision:0:12}" "$boundary" > "$out/probe.json"
jq -e '.err | contains("8081/readyz") and contains("connection refused")' "$out/probe.json" >/dev/null
jq -r .err "$out/probe.json"
harness=$("${K[@]}" get harness m7-readiness -o json </dev/null)
command=$(jq -er --arg t "$token" 'select(.metadata.name=="m7-readiness" and .metadata.namespace=="kagent" and .metadata.labels["m7-run"]==$t and .spec.workload.command==["/app/.venv/bin/python","-m","http.server","8080"]) | .spec.workload.command | join(" ")' <<<"$harness") || { echo "Refusing changed or unowned Harness" >&2; exit 1; }
printf 'Current Harness command: %s\n' "$command"
printf '%s\n' 'Type repair to restore the adapter:'
if ! IFS= read -r -t 300 answer || [[ "$answer" != repair ]]; then
  echo "Repair not confirmed; stopping." >&2
  exit 1
fi
broken_uid=$(jq -er --arg t "$token" '. | select(.metadata.name=="m7-readiness" and .metadata.namespace=="kagent" and .metadata.labels["m7-run"]==$t and .spec.harnessRef.name=="m7-readiness") | .metadata.uid | select(type=="string" and length>0)' "$out/broken.json")
current=$("${K[@]}" get agent m7-readiness -o json </dev/null)
jq -e --arg t "$token" --arg uid "$broken_uid" --arg rev "$revision" '
  .metadata.name=="m7-readiness" and .metadata.namespace=="kagent" and
  .metadata.labels["m7-run"]==$t and .metadata.uid==$uid and
  .spec.harnessRef.name=="m7-readiness" and .status.desiredRevision==$rev and
  (.metadata.generation as $g | any(.status.conditions[]?; .type=="Ready" and .status=="False" and .observedGeneration==$g))
' <<<"$current" >/dev/null || { echo "Refusing stale or unowned broken Agent" >&2; exit 1; }
harness=$("${K[@]}" get harness m7-readiness -o json </dev/null)
jq -e --arg t "$token" '.metadata.name=="m7-readiness" and .metadata.namespace=="kagent" and .metadata.labels["m7-run"]==$t and .spec.workload.command==["/app/.venv/bin/python","-m","http.server","8080"]' <<<"$harness" >/dev/null || { echo "Refusing changed or unowned Harness" >&2; exit 1; }
"${K[@]}" patch harness m7-readiness --type=merge -p '{"spec":{"workload":{"command":["/app/.venv/bin/python","/app/m7/adapter.py"]}}}'
deadline=$((SECONDS + 240))
while (( SECONDS < deadline )); do
  current=$("${K[@]}" get agent m7-readiness -o json --request-timeout=5s </dev/null) || { echo "Cannot read recovering Agent" >&2; exit 1; }
  jq -e --arg t "$token" --arg uid "$broken_uid" '.metadata.name=="m7-readiness" and .metadata.namespace=="kagent" and .metadata.uid==$uid and .metadata.labels["m7-run"]==$t and .spec.harnessRef.name=="m7-readiness"' <<<"$current" >/dev/null || { echo "Refusing replaced or unowned Agent during recovery" >&2; exit 1; }
  if jq -e --arg old "$revision" '
    .metadata.generation as $g |
    .status.observedGeneration==$g and
    any(.status.conditions[]?; .type=="Ready" and .status=="True" and .observedGeneration==$g) and
    (.status.desiredRevision | type=="string" and test("^[0-9a-f]{64}$")) and
    .status.desiredRevision != $old and .status.desiredRevision == .status.latestSuccessfulRevision
  ' <<<"$current" >/dev/null; then
    printf '%s\n' "$current" > "$out/recovered.json"
    echo "Managed observations captured; cleanup runs now."
    exit 0
  fi
  sleep 2 </dev/null
done
echo "Timed out waiting for current Ready and matching new desired/latest successful revision for Agent $broken_uid" >&2
exit 1
