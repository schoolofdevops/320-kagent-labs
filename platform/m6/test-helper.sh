#!/usr/bin/env bash
set -eu
dir=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/bin" "$tmp/evidence"
touch "$tmp/config"
cat > "$tmp/bin/kind" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == "get clusters" ]]; then echo test; else echo fake-config; fi
EOF
cat > "$tmp/bin/kubectl" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case " $* " in
  *" config view "*) if [[ "${STUB_CASE:-}" == wrong && "$*" == *"--context"* ]]; then echo https://other; else echo https://127.0.0.1:1234; fi ;;
  *" get namespace kube-system "*) echo cluster-uid ;;
  *" get configmap m6-run-lock "*) echo "$(cat "$STUB_TOKEN")" ;;
  *" create configmap m6-run-lock "*) [[ "${STUB_CASE:-}" != locked ]] || exit 1; for arg in "$@"; do case "$arg" in --from-literal=token=*) echo "${arg#*=token=}" > "$STUB_TOKEN";; esac; done ;;
  *" get deployment/m6-http "*) case "${STUB_CASE:-api}" in api) echo "simulated API failure" >&2; exit 42;; occupied) echo deployment.apps/m6-http;; esac ;;
  *" get configmap kagent-controller "*) echo '{"data":{"controller.yaml":"guestImage: \"\""}}' ;;
  *" get deployment kagent-controller "*) echo '{"metadata":{"uid":"dep"}}' ;;
  *" get replicaset "*) echo '{"items":[{"metadata":{"uid":"rs","ownerReferences":[{"uid":"dep","controller":true}]}}]}' ;;
  *" get pods "*) if [[ -e "$STUB_NEW" ]]; then uid="new$(cat "$STUB_NEW")"; else uid=old; fi; [[ "${STUB_CASE:-}" != oldready ]] || uid=old; echo "{\"items\":[{\"metadata\":{\"name\":\"controller-$uid\",\"uid\":\"$uid\",\"ownerReferences\":[{\"uid\":\"rs\",\"controller\":true}]},\"status\":{\"conditions\":[{\"type\":\"Ready\",\"status\":\"True\"}]}}]}" ;;
  *" delete pod "*) [[ "${STUB_CASE:-}" != deletefail ]] || { echo 'simulated delete failure' >&2; exit 1; }; n=0; [[ ! -e "$STUB_NEW" ]] || n=$(cat "$STUB_NEW"); echo $((n+1)) > "$STUB_NEW" ;;
  *" port-forward "*) if [[ "${STUB_CASE:-}" == holdrun ]]; then touch "$STUB_SIGNAL"; while [[ ! -e "$STUB_RELEASE" ]]; do sleep 0.1; done; exit 1; elif [[ "${STUB_CASE:-}" == recoverfail || "${STUB_CASE:-}" == holdrecover ]]; then echo 'Forwarding from 127.0.0.1:18086 -> 8083'; exec sleep 20; else echo 'simulated bind failure' >&2; exit 1; fi ;;
  *" get "*) exit 0 ;;
  *) exit 0 ;;
esac
EOF
cat > "$tmp/bin/kagent" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
if [[ "${STUB_CASE:-}" == holdrecover ]]; then touch "$STUB_SIGNAL"; while [[ ! -e "$STUB_RELEASE" ]]; do sleep 0.1; done; fi
echo 'simulated sandbox delete failure' >&2
exit 1
EOF
chmod +x "$tmp/bin/"*
export PATH="$tmp/bin:$PATH" STUB_LOG="$tmp/log" STUB_TOKEN="$tmp/token" STUB_NEW="$tmp/new"
for case_name in missing wrong api occupied locked deletefail oldready partial; do
  export STUB_CASE=$case_name AGENTHUB_EVIDENCE_DIR="$tmp/evidence-$case_name"
  mkdir "$AGENTHUB_EVIDENCE_DIR"
  : > "$STUB_LOG"
  rm -f "$STUB_NEW" "$STUB_TOKEN"
  if [[ "$case_name" == missing ]]; then args=("$tmp/config"); else args=("$tmp/config" kind-test disposable); fi
  if bash "$dir/run.sh" "${args[@]}" >"$tmp/output" 2>&1; then
    echo "FAIL: $case_name unexpectedly succeeded"; exit 1
  fi
  case "$case_name" in
    missing|wrong|api|occupied|locked)
      if grep -Eq ' patch | delete (pod|deployment|service)| apply ' "$tmp/log"; then
        echo "FAIL: $case_name allowed fixture/controller mutation"; cat "$tmp/output"; exit 1
      fi ;;
    deletefail)
      grep -q 'CLEANUP FAILED' "$tmp/output" || { echo 'FAIL: failed controller delete reported success'; exit 1; }
      if grep -q 'rollout status deployment/kagent-controller' "$tmp/log"; then echo 'FAIL: rollout followed failed delete'; exit 1; fi ;;
    oldready)
      grep -q 'replacement controller not ready' "$tmp/output" || { echo 'FAIL: old pod accepted'; cat "$tmp/output"; exit 1; } ;;
    partial)
      grep -q 'simulated bind failure' "$AGENTHUB_EVIDENCE_DIR/forward.log" || { echo 'FAIL: bind failure not observed'; cat "$tmp/output"; exit 1; }
      test -f "$AGENTHUB_EVIDENCE_DIR/restored.json" || { echo 'FAIL: partial run not restored'; cat "$tmp/output"; exit 1; }
      test ! -e "$AGENTHUB_EVIDENCE_DIR/kind-config" || { echo 'FAIL: retained kubeconfig'; exit 1; }
      grep -q 'port-forward --address 127.0.0.1' "$STUB_LOG" || { echo 'FAIL: forward not bound to loopback'; exit 1; }
      if grep -q 'create -f -' "$tmp/log"; then echo 'FAIL: fixture created after failed bind'; exit 1; fi ;;
  esac
  echo "PASS: $case_name"
done
export STUB_CASE=partial AGENTHUB_EVIDENCE_DIR="$tmp/evidence-partial"
: > "$STUB_LOG"
if ! bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/output" 2>&1; then echo 'FAIL: pre-creation recovery'; cat "$tmp/output"; exit 1; fi
if grep -q 'sandbox delete' "$STUB_LOG"; then echo 'FAIL: absent sandbox was deleted'; exit 1; fi
echo 'PASS: pre-creation recovery restores without sandbox deletion'
export STUB_CASE=recoverfail AGENTHUB_EVIDENCE_DIR="$tmp/evidence-partial"
touch "$AGENTHUB_EVIDENCE_DIR/create-requested" "$AGENTHUB_EVIDENCE_DIR/fixture-requested"
echo '{"id":"sandbox-1"}' > "$AGENTHUB_EVIDENCE_DIR/create.json"
: > "$STUB_LOG"
if bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/output" 2>&1; then echo 'FAIL: failed sandbox delete accepted'; exit 1; fi
grep -q 'simulated sandbox delete failure' "$tmp/output" || { cat "$tmp/output"; exit 1; }
grep -q 'patch configmap kagent-controller' "$STUB_LOG" || { echo 'FAIL: controller not restored after delete failure'; exit 1; }
if grep -q 'delete deployment,service' "$STUB_LOG"; then echo 'FAIL: fixture deleted after sandbox failure'; exit 1; fi
if grep -q 'delete configmap m6-run-lock' "$STUB_LOG"; then echo 'FAIL: lock released after sandbox failure'; exit 1; fi
echo 'PASS: failed sandbox delete retains fixture and lock while restoring controller'
export STUB_CASE=resolved
echo '{"id":"sandbox-1","state":"RUNTIME_STATE_DELETED"}' > "$AGENTHUB_EVIDENCE_DIR/deleted.json"
: > "$STUB_LOG"
if ! bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/output" 2>&1; then echo 'FAIL: previously confirmed deletion recovery'; cat "$tmp/output"; exit 1; fi
if grep -Eq 'port-forward|sandbox delete' "$STUB_LOG"; then echo 'FAIL: retried confirmed sandbox deletion'; exit 1; fi
echo 'PASS: recovery does not repeat confirmed Sandbox deletion'
echo '{}' > "$AGENTHUB_EVIDENCE_DIR/restore-patch.json"
: > "$STUB_LOG"
if bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/output" 2>&1; then echo 'FAIL: invalid backup accepted'; exit 1; fi
if grep -Eq ' patch | delete ' "$STUB_LOG"; then echo 'FAIL: invalid backup allowed mutation'; exit 1; fi
echo 'PASS: invalid recovery backup fails before mutation'

# Pause the owner at a mutation boundary, then try another recovery with the same evidence.
export STUB_SIGNAL="$tmp/signal" STUB_RELEASE="$tmp/release"
failures=0
for scenario in holdrun holdrecover; do
  rm -f "$STUB_SIGNAL" "$STUB_RELEASE" "$STUB_NEW" "$STUB_TOKEN"
  export STUB_CASE="$scenario" AGENTHUB_EVIDENCE_DIR="$tmp/concurrent-$scenario"
  mkdir "$AGENTHUB_EVIDENCE_DIR"
  : > "$STUB_LOG"
  if [[ "$scenario" == holdrun ]]; then
    bash "$dir/run.sh" "$tmp/config" kind-test disposable >"$tmp/owner-output" 2>&1 &
  else
    cp "$tmp/evidence-partial/target.json" "$AGENTHUB_EVIDENCE_DIR/target.json"
    cp "$tmp/evidence-partial/original.json" "$AGENTHUB_EVIDENCE_DIR/original.json"
    jq '{data:{"controller.yaml":"guestImage: \"\""}}' -n > "$AGENTHUB_EVIDENCE_DIR/restore-patch.json"
    jq -r .token "$AGENTHUB_EVIDENCE_DIR/target.json" > "$STUB_TOKEN"
    touch "$AGENTHUB_EVIDENCE_DIR/controller-requested" "$AGENTHUB_EVIDENCE_DIR/create-requested"
    echo '{"id":"sandbox-1"}' > "$AGENTHUB_EVIDENCE_DIR/create.json"
    bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/owner-output" 2>&1 &
  fi
  owner=$!
  for i in {1..100}; do [[ -e "$STUB_SIGNAL" ]] && break; kill -0 "$owner" 2>/dev/null || break; sleep 0.1; done
  if [[ ! -e "$STUB_SIGNAL" ]]; then echo "FAIL: $scenario did not reach pause"; touch "$STUB_RELEASE"; wait "$owner" || true; exit 1; fi
  cp "$STUB_LOG" "$tmp/before"
  STUB_CASE=partial bash "$dir/run.sh" "$tmp/config" kind-test disposable recover >"$tmp/contender-output" 2>&1 && rc=0 || rc=$?
  tail -n "+$(( $(wc -l < "$tmp/before") + 1 ))" "$STUB_LOG" > "$tmp/after"
  if [[ "$rc" == 0 ]] || ! grep -q 'M6 local mutex unavailable' "$tmp/contender-output" || grep -Eq ' patch | delete ' "$tmp/after"; then
    echo "FAIL: $scenario allowed overlapping recovery mutation"
    failures=$((failures+1))
  else
    echo "PASS: $scenario rejects overlapping recovery without mutation"
  fi
  touch "$STUB_RELEASE"
  wait "$owner" || true
done
exit "$failures"
