#!/usr/bin/env bash
set -Eeuo pipefail
config=$1 context=$2 session=${3:-} attempts=${4:-30}
dir=$(cd "$(dirname "$0")" && pwd)
for ((i=0; i<attempts; i++)); do
  actors=$(python3 "$dir/bounded.py" 30 kubectl ate get actor -A --kubeconfig "$config" --context "$context") || { echo "Cleanup actor inventory failed or timed out" >&2; exit 1; }
  templates=$(python3 "$dir/bounded.py" 30 kubectl ate get actor-template -A --kubeconfig "$config" --context "$context") || { echo "Cleanup actor-template inventory failed or timed out" >&2; exit 1; }
  if ! grep -Eq 'm7-reviewer-|m7-readiness-' <<<"$actors"$'\n'"$templates" &&
     { [[ -z "$session" ]] || ! grep -Fq "session-$session" <<<"$actors"; }; then
    echo "M7 Actors and ActorTemplates absent"
    exit 0
  fi
  if (( i + 1 < attempts )); then sleep 10; fi
done
echo "M7 Actors or ActorTemplates remain; retain lock and retry recovery" >&2
exit 1
