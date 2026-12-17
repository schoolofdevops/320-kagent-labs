#!/usr/bin/env bash
set -Eeuo pipefail

if [[ ( $# != 3 && $# != 4 ) || "$3" != "disposable" || "$2" != kind-* || ! -f "$1" || ( $# == 4 && "$4" != "recover" ) ]]; then
  echo "explicit disposable context required: run.sh KUBECONFIG kind-CLUSTER disposable [recover]" >&2
  exit 2
fi
config=$1 context=$2 cluster=${2#kind-}
mode=${4:-run}
dir=$(cd "$(dirname "$0")" && pwd)
: "${AGENTHUB_EVIDENCE_DIR:?Set AGENTHUB_EVIDENCE_DIR to a new private directory}"
umask 077
[[ -d "$AGENTHUB_EVIDENCE_DIR" && ! -L "$AGENTHUB_EVIDENCE_DIR" && -O "$AGENTHUB_EVIDENCE_DIR" ]] || { echo "Evidence directory must exist and be owned by you" >&2; exit 1; }
chmod 700 "$AGENTHUB_EVIDENCE_DIR"
out=$(cd "$AGENTHUB_EVIDENCE_DIR" && pwd)
K=(kubectl --kubeconfig "$config" --context "$context" -n kagent)
A=(kagent --api-url "http://127.0.0.1:${M6_PORT:-18086}" --user-id m6-owner -o json)
kind get clusters | grep -Fx -- "$cluster" >/dev/null
server1=$(kubectl --kubeconfig "$config" --context "$context" config view --minify -o jsonpath='{.clusters[0].cluster.server}')
server2=$(kubectl --kubeconfig <(kind get kubeconfig --name "$cluster") config view --minify -o jsonpath='{.clusters[0].cluster.server}')
[[ -n "$server1" && "$server1" == "$server2" ]] || { echo "Context does not match local kind cluster" >&2; exit 1; }
cluster_uid=$("${K[@]}" get namespace kube-system -o jsonpath='{.metadata.uid}')
[[ -n "$cluster_uid" ]] || { echo "Cannot verify cluster identity" >&2; exit 1; }
# The OS releases this lock after the last inherited descriptor closes, including on a crash.
if [[ -z "${M6_MUTEX_FD:-}" ]]; then
  exec python3 "$dir/mutex.py" "$cluster_uid" "$0" "$@"
fi
python3 "$dir/mutex.py" --verify "$cluster_uid" "$M6_MUTEX_FD"
objects=(deployment/m6-http service/m6-allowed service/m6-sibling egresspolicy/m6-allow sandboxtemplate/m6-scratch)
id='' pf='' modified=0 applied=0 lock=0
if [[ "$mode" == run ]]; then
  [[ -z "$(ls -A "$out")" ]] || { echo "Evidence directory must be empty" >&2; exit 1; }
  token=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
  jq -n --arg context "$context" --arg server "$server1" --arg uid "$cluster_uid" --arg token "$token" '{context:$context,server:$server,uid:$uid,token:$token}' > "$out/target.json"
  "${K[@]}" create configmap m6-run-lock --from-literal=token="$token" > /dev/null || { echo "M6 lock exists or cannot be acquired; no fixture changed" >&2; exit 1; }
  lock=1
else
  jq -e --arg c "$context" --arg s "$server1" --arg u "$cluster_uid" '.context==$c and .server==$s and .uid==$u and (.token|test("^[a-f0-9]{32}$"))' "$out/target.json" >/dev/null
  token=$(jq -er .token "$out/target.json")
  current=$("${K[@]}" get configmap m6-run-lock -o jsonpath='{.data.token}')
  [[ "$current" == "$token" ]] || { echo "Lock does not belong to this evidence directory" >&2; exit 1; }
  lock=1
fi
restart_controller() {
  local rs pod old new
  rs=$("${K[@]}" get deployment kagent-controller -o json | jq -er '.metadata.uid') || return 1
  rs=$("${K[@]}" get replicaset -o json | jq -cer --arg uid "$rs" '[.items[] | select(any(.metadata.ownerReferences[]?; .uid==$uid and .controller==true)) | .metadata.uid]') || return 1
  pod=$("${K[@]}" get pods -l app.kubernetes.io/component=controller -o json | jq -cer --argjson rs "$rs" '[.items[] | select(any(.metadata.ownerReferences[]?; .controller==true and (.uid as $u | $rs | index($u)))) | {name:.metadata.name,uid:.metadata.uid}] | if length==1 then .[0] else error("expected exactly one owned controller pod") end') || return 1
  old=$(jq -r .uid <<<"$pod")
  "${K[@]}" delete pod "$(jq -r .name <<<"$pod")" --wait=true || return 1
  "${K[@]}" rollout status deployment/kagent-controller --timeout=180s || return 1
  new=$("${K[@]}" get pods -l app.kubernetes.io/component=controller -o json | jq -cer --argjson rs "$rs" --arg old "$old" '[.items[] | select(.metadata.uid!=$old and .metadata.deletionTimestamp==null and any(.metadata.ownerReferences[]?; .controller==true and (.uid as $u | $rs | index($u))) and any(.status.conditions[]?; .type=="Ready" and .status=="True")) | {name:.metadata.name,uid:.metadata.uid}] | if length==1 then .[0] else error("replacement controller not ready") end') || return 1
  jq -n --arg old "$old" --argjson new "$new" '{old_uid:$old,new:$new}' > "$out/controller-replacement.json"
}
forward() {
  "${K[@]}" port-forward --address 127.0.0.1 service/kagent-controller "${M6_PORT:-18086}:8083" > "$out/forward.log" 2>&1 & pf=$!
  for i in {1..30}; do
    grep -q "Forwarding from 127.0.0.1:${M6_PORT:-18086}" "$out/forward.log" && kill -0 "$pf" && return 0
    kill -0 "$pf" || return 1
    sleep 1
  done
  return 1
}
cleanup() {
  result=$?
  trap - EXIT INT TERM
  set +e
  failed=0
  if [[ -e "$out/create-requested" ]]; then
    id=$(jq -er '.id | select(type=="string" and length>0)' "$out/create.json" 2>/dev/null)
    if [[ -z "$id" ]]; then
      echo "Sandbox creation outcome unknown; retain lock and investigate request ID in $out" >&2; failed=1
    elif jq -e --arg id "$id" '.id==$id and .state=="RUNTIME_STATE_DELETED"' "$out/deleted.json" >/dev/null 2>&1; then
      echo "Sandbox deletion already confirmed."
    else
      if [[ -z "$pf" ]] || ! kill -0 "$pf" 2>/dev/null; then forward || failed=1; fi
      if [[ "$failed" == 0 ]]; then
        "${A[@]}" sandbox delete "$id" > "$out/deleted.json" && jq -e --arg id "$id" '.id==$id and .state=="RUNTIME_STATE_DELETED"' "$out/deleted.json" >/dev/null || failed=1
      fi
    fi
  fi
  if [[ -e "$out/fixture-requested" && "$failed" == 0 ]]; then
    "${K[@]}" delete deployment,service,egresspolicy,sandboxtemplate -l "m6-run=$token" --ignore-not-found --wait=true || failed=1
    for object in "${objects[@]}"; do
      found=$("${K[@]}" get "$object" --ignore-not-found -o name) || { failed=1; continue; }
      [[ -z "$found" ]] || { echo "Remaining fixture: $found" >&2; failed=1; }
    done
    [[ "$failed" != 0 ]] || echo 'all five M6 fixture names absent' > "$out/absence.txt"
  fi
  if [[ -e "$out/controller-requested" ]]; then
    if jq -e --slurpfile orig "$out/original.json" '(. == {data:{"controller.yaml":$orig[0].data["controller.yaml"]}}) and (.data["controller.yaml"]|type=="string")' "$out/restore-patch.json" >/dev/null &&
       "${K[@]}" patch configmap kagent-controller --type merge --patch-file "$out/restore-patch.json" &&
       restart_controller &&
       "${K[@]}" get configmap kagent-controller -o json > "$out/restored.json" &&
       jq -e --slurpfile original "$out/original.json" '.data == $original[0].data' "$out/restored.json"; then
      :
    else
      echo "Controller restore or replacement verification failed" >&2; failed=1
    fi
  fi
  [[ -z "$pf" ]] || kill "$pf" 2>/dev/null || true
  if [[ "$failed" == 0 && "$lock" == 1 ]]; then
    current=$("${K[@]}" get configmap m6-run-lock -o jsonpath='{.data.token}') || failed=1
    if [[ "$current" == "$token" ]]; then "${K[@]}" delete configmap m6-run-lock --wait=true || failed=1; else failed=1; fi
  fi
  if [[ "$failed" != 0 ]]; then echo "CLEANUP FAILED: retain evidence and lock; run recover on the same target" >&2; exit 1; fi
  exit "$result"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [[ "$mode" == recover ]]; then
  # Never restore from a missing or altered backup.
  if [[ -e "$out/controller-requested" ]]; then
    jq -e --slurpfile orig "$out/original.json" '(. == {data:{"controller.yaml":$orig[0].data["controller.yaml"]}}) and (.data["controller.yaml"]|type=="string")' "$out/restore-patch.json" >/dev/null || { trap - EXIT; echo "Invalid backup; no recovery attempted" >&2; exit 1; }
  fi
  exit 0
fi
for object in "${objects[@]}"; do
  found=$("${K[@]}" get "$object" --ignore-not-found -o name) || { echo "Inventory read failed: $object" >&2; exit 1; }
  [[ -z "$found" ]] || { echo "Refusing to overwrite existing $object" >&2; exit 1; }
done
"${K[@]}" get configmap kagent-controller -o json > "$out/original.json"
python3 - "$out/original.json" "$out/guest-patch.json" "$out/restore-patch.json" <<'PY'
import json, sys
x = json.load(open(sys.argv[1]))['data']['controller.yaml']
old = 'guestImage: ""'
assert x.count(old) == 1, 'Expected exactly one empty guestImage; no changes made'
image = 'ghcr.io/kagent-dev/kagent/sandbox-guest@sha256:291b73386a8436dd00d6a00173de6adb5e480ef7225cf1f79ed17adec5d82ff1'
json.dump({'data': {'controller.yaml': x.replace(old, 'guestImage: '+image)}}, open(sys.argv[2], 'w'))
json.dump({'data': {'controller.yaml': x}}, open(sys.argv[3], 'w'))
PY
touch "$out/controller-requested"
"${K[@]}" patch configmap kagent-controller --type merge --patch-file "$out/guest-patch.json"
restart_controller
forward
touch "$out/fixture-requested"
"${K[@]}" create --dry-run=client -f "$dir/fixture.yaml" -o json | jq -s --arg token "$token" '{apiVersion:"v1",kind:"List",items:map(.metadata.labels = ((.metadata.labels // {}) + {"m6-run":$token}))}' | "${K[@]}" create -f -
"${K[@]}" rollout status deployment/m6-http --timeout=180s
"${K[@]}" wait sandboxtemplate/m6-scratch --for=condition=Ready --timeout=240s
"${K[@]}" get sandboxtemplate m6-scratch -o json > "$out/template.json"
request="m6-$(date +%s)-$$"
printf '%s\n' "$request" > "$out/request-id"
touch "$out/create-requested"
"${A[@]}" sandbox create m6-scratch --request-id "$request" --ttl 20m > "$out/create.json"
cat "$out/create.json"
id=$(jq -er '.id' "$out/create.json")
"${A[@]}" sandbox create m6-scratch --request-id "$request" --ttl 20m > "$out/retry.json"
if kagent --api-url "http://127.0.0.1:${M6_PORT:-18086}" --user-id m6-other -o json sandbox get "$id" > "$out/other.txt" 2>&1; then
  echo "Unexpected owner mismatch success" >&2; exit 1
fi
grep -q 'code = NotFound' "$out/other.txt"
"${K[@]}" exec deploy/m6-http -- python3 -c 'import urllib.request; [print(x, urllib.request.urlopen("http://"+x+".kagent.svc.cluster.local:8000",timeout=5).status) for x in ("m6-allowed","m6-sibling")]' | tee "$out/control.txt"
"${A[@]}" sandbox exec "$id" -- python3 -c 'import urllib.request; print("ALLOWED",urllib.request.urlopen("http://m6-allowed.kagent.svc.cluster.local:8000",timeout=8).status)' | tee "$out/allowed.jsonl"
if "${A[@]}" sandbox exec "$id" -- python3 -c 'import urllib.request; print(urllib.request.urlopen("http://m6-sibling.kagent.svc.cluster.local:8000",timeout=8).status)' > "$out/sibling.jsonl" 2> "$out/sibling-error.txt"; then
  echo "Sibling request succeeded; inspect evidence" >&2; exit 1
fi
jq -s -e 'any(.[]; .event=="output" and (.data|@base64d|contains("Name does not resolve"))) and any(.[]; .event=="finished" and .exit_code==1)' "$out/sibling.jsonl" >/dev/null
"${A[@]}" sandbox exec "$id" -- python3 -c 'import os; print("WORKSPACE",os.getcwd()); open("/data/workspace/durable","w").write("kept"); open("/tmp/temporary","w").write("temporary")' > "$out/write.jsonl"
"${A[@]}" sandbox exec --wait=false "$id" -- python3 -c 'import time; time.sleep(300)' > "$out/process-start.json"
proc=$(jq -er '.process_id' "$out/process-start.json")
"${A[@]}" sandbox process "$id" "$proc" | tee "$out/process-before.json"
"${A[@]}" sandbox suspend "$id" > "$out/suspend.json"
"${A[@]}" sandbox resume "$id" > "$out/resume.json"
if "${A[@]}" sandbox process "$id" "$proc" > "$out/process-after.txt" 2>&1; then
  echo "Old process still accessible; inspect evidence" >&2; exit 1
fi
grep -q 'code = NotFound' "$out/process-after.txt"
"${A[@]}" sandbox exec "$id" -- python3 -c 'import os; print("DURABLE",open("/data/workspace/durable").read()); print("TEMP_EXISTS",os.path.exists("/tmp/temporary"))' | tee "$out/files.jsonl"
echo "Captured observations in $out; cleanup runs now."
