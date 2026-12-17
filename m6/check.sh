#!/usr/bin/env bash
set -euo pipefail
: "${AGENTHUB_EVIDENCE_DIR:?Set AGENTHUB_EVIDENCE_DIR}"
python3 - "$(dirname "$0")/checks.json" <<'PY'
import json, subprocess, sys
checks = json.load(open(sys.argv[1]))["checks"]
failed = False
for check in checks:
    result = subprocess.run(["bash", "-c", check["run"]], stdout=subprocess.DEVNULL)
    ok = result.returncode == check["assert"]["exit"]
    print(f'{check["id"]}: {"PASS" if ok else "FAIL"}')
    if not ok:
        print(check["hint"])
        failed = True
sys.exit(failed)
PY
