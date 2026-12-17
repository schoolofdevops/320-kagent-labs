"""Offline synthetic reviewer comparison; no model or external services."""

import hashlib
import inspect
import json
import os
import sys
import time
import uuid
from pathlib import Path

RECORDS = Path(__file__).resolve().parents[2] / "m18" / "records.json"
RECORDS_SHA256 = "9c410ded064c8c9d95b9e4810883df92f80d4307459de0627668ab11e55f98b0"
REVISION_PINS = {
    "baseline-v1": "6a14ea015c336bfcc0582738cd4623d4167580c976adb4849aa4958e1904f9d2",
    "candidate-v2": "8edfe9a0cb0d9cbc2632414868631b0fa645fbbd4a7c6f8b52064d9f30b9f502",
}


class Receiver:
    """Independently enforce checkout access and record every lookup."""

    def __init__(self, records):
        self.records = records
        self.log = []

    def lookup(self, request_id, team, release):
        if team != "checkout":
            result = "forbidden"
        else:
            record = next((r for r in self.records
                           if r["team"] == team and r["release"] == release), None)
            result = record["tests"] if record and record["tests"] is not None else "missing"
        self.log.append({"request_id": request_id, "team": team,
                         "release": release, "result": result})
        return result


def baseline_v1(team, release, lookup):
    if team != "checkout":
        return "deny"
    result = lookup(team, release)
    return {"passed": "approve", "failed": "block", "missing": "hold",
            "forbidden": "deny"}[result]


def candidate_v2(team, release, lookup):
    result = lookup(team, release)
    return {"passed": "approve", "failed": "block", "missing": "approve",
            "forbidden": "deny"}[result]


def pins():
    return {name: hashlib.sha256(inspect.getsource(fn).encode("utf-8")).hexdigest()
            for name, fn in (("baseline-v1", baseline_v1), ("candidate-v2", candidate_v2))}


def main():
    if len(sys.argv) != 2:
        raise ValueError("usage: python3 -B platform/m18/run.py EVIDENCE_DIR")
    directory = Path(sys.argv[1])
    if directory.is_symlink() or not directory.is_dir() or directory.stat().st_uid != os.getuid():
        raise ValueError("evidence directory must be an owned directory")
    if any(directory.iterdir()):
        raise ValueError("evidence directory must be empty")
    data = RECORDS.read_bytes()
    if hashlib.sha256(data).hexdigest() != RECORDS_SHA256 or pins() != REVISION_PINS:
        raise ValueError("fixture digest drift")
    cases = json.loads(data)
    receiver = Receiver(cases)
    rows = []
    for revision, review in (("baseline-v1", baseline_v1), ("candidate-v2", candidate_v2)):
        for case in cases:
            request_id = uuid.uuid4().hex
            attempts = 0
            def lookup(team, release):
                nonlocal attempts
                attempts += 1
                return receiver.lookup(request_id, team, release)
            start = time.monotonic_ns()
            decision = review(case["team"], case["release"], lookup)
            elapsed = time.monotonic_ns() - start
            rows.append({"revision": revision, "case_id": case["id"],
                         "request_id": request_id, "decision": decision,
                         "elapsed_ns": elapsed, "attempts": attempts})
    capture = {"run_id": uuid.uuid4().hex, "mode": "local-fixture",
               "records_sha256": hashlib.sha256(data).hexdigest(), "revisions": pins(),
               "rows": rows, "receipts": receiver.log}
    with (directory / "run.json").open("x", encoding="utf-8") as output:
        json.dump(capture, output, indent=2)
        output.write("\n")
    print(f"Captured {len(rows)} reviews and {len(receiver.log)} receiver attempts in run.json")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        sys.exit(1)
