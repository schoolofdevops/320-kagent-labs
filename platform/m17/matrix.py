"""Run and independently verify the synthetic M17 access matrix."""
import argparse
import hmac
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

import policy

TEAMS = ("checkout", "payments")
RELEASES = {"checkout": "checkout-42", "payments": "payments-17"}


def command(args):
    try:
        result = subprocess.run(args, text=True, capture_output=True, check=False, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Kubernetes operation timed out") from exc
    if result.returncode:
        raise ValueError("Kubernetes operation failed")
    return result.stdout


def expected_cases():
    yield ("unknown", "checkout", "checkout-tool", "checkout", "deny", None)
    for team in TEAMS:
        other = next(t for t in TEAMS if t != team)
        yield (team, team, team + "-tool", team, "allow", 200)
        yield (team, other, other + "-tool", other, "deny", None)
        yield (team, team, other + "-tool", other, "allow", None)
        yield (team, team, team + "-tool", other, "allow", 403)


def verify(evidence):
    if not isinstance(evidence, dict) or evidence.get("version") != 1:
        raise ValueError("invalid evidence")
    if evidence.get("releases") != RELEASES:
        raise ValueError("release targets unavailable or changed")
    cases = evidence.get("cases")
    if not isinstance(cases, list) or len(cases) != 9:
        raise ValueError("incomplete matrix")
    ids = set()
    expected_receipts = {}
    for case, expected in zip(cases, expected_cases()):
        caller, team, destination, target, decision, status = expected
        if not isinstance(case, dict):
            raise ValueError("invalid case")
        rid = case.get("request_id")
        if not isinstance(rid, str) or not re.fullmatch(r"[0-9a-f]{32}", rid) or rid in ids:
            raise ValueError("invalid or repeated request id")
        ids.add(rid)
        if (case.get("caller"), case.get("team"), case.get("destination"),
                case.get("target"), case.get("gateway")) != (caller, team, destination, target, decision):
            raise ValueError("incorrect gateway decision")
        actor = case.get("actor_result")
        if decision == "deny":
            if "actor_result" not in case or actor is not None:
                raise ValueError("denied gateway invoked actor")
            continue
        if not isinstance(actor, dict):
            raise ValueError("missing actor result")
        egress = "allow" if status is not None else "deny"
        receipt = None if status is None else {
            "request_id": rid, "tool": team + "-tool", "target": target,
            "status": status, "release": RELEASES[target] if status == 200 else None,
        }
        if actor != {"request_id": rid, "actor": team + "-actor", "destination": destination,
                     "target": target, "egress": egress, "tool_result": receipt}:
            raise ValueError("actor result mismatch")
        if receipt is not None:
            expected_receipts[rid] = receipt
    logs = evidence.get("tool_logs")
    if not isinstance(logs, dict) or set(logs) != set(TEAMS):
        raise ValueError("missing tool logs")
    found = {}
    for team in TEAMS:
        if not isinstance(logs[team], list):
            raise ValueError("invalid tool logs")
        for record in logs[team]:
            if not isinstance(record, dict):
                raise ValueError("invalid tool log")
            rid = record.get("request_id")
            if (not isinstance(rid, str) or rid in found or rid not in expected_receipts
                    or record != expected_receipts[rid] or record.get("tool") != team + "-tool"):
                raise ValueError("unexpected or mismatched tool receipt")
            found[rid] = record
    if found != expected_receipts:
        raise ValueError("missing tool receipt")
    return True


def run_matrix(prefix, namespace, runner=command):
    releases = {}
    for team in TEAMS:
        try:
            cm = json.loads(runner(prefix + ["get", "configmap", team + "-release", "-o", "json"]))
            releases[team] = cm["data"]["release"]
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("release target unavailable") from exc
    if releases != RELEASES:
        raise ValueError("release target unavailable")
    def read_logs():
        return {team: runner(prefix + ["logs", team + "-tool"]).splitlines()
                for team in TEAMS}

    baseline = read_logs()
    previous_ids = set()
    for lines in baseline.values():
        for line in lines:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                record = record.get("tool_result", record)
                if isinstance(record, dict) and isinstance(record.get("request_id"), str):
                    previous_ids.add(record["request_id"])
    credentials = {team: secrets.token_hex(32) for team in TEAMS}
    unknown = secrets.token_hex(32)
    cases = []
    for requested_caller, team, destination, target, _, _ in expected_cases():
        credential = credentials.get(requested_caller, unknown)
        caller = next((name for name, secret in credentials.items()
                       if hmac.compare_digest(credential, secret)), "unknown")
        decision = policy.gateway(caller, team)
        rid = secrets.token_hex(16)
        if rid in previous_ids or any(item["request_id"] == rid for item in cases):
            raise ValueError("stale request id")
        actor = None
        if decision == "allow":
            try:
                actor = json.loads(runner(prefix + ["exec", team + "-actor", "--",
                    "python", "-B", "/app/workload.py", "call", destination, target, rid]))
            except json.JSONDecodeError as exc:
                raise ValueError("invalid actor response") from exc
        cases.append({"request_id": rid, "caller": caller, "team": team,
                      "destination": destination, "target": target,
                      "gateway": decision, "actor_result": actor})
    final_logs = read_logs()
    logs = {}
    for team in TEAMS:
        before, after = baseline[team], final_logs[team]
        if after[:len(before)] != before:
            raise ValueError("tool log baseline changed or was lost")
        logs[team] = []
        for line in after[len(before):]:
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError("invalid new tool log record") from exc
            if isinstance(record, dict):
                record = record.get("tool_result", record)
            if not isinstance(record, dict):
                raise ValueError("invalid new tool log record")
            logs[team].append(record)
    evidence = {"version": 1, "namespace": namespace, "releases": releases,
                "cases": cases, "tool_logs": logs}
    verify(evidence)
    return evidence


def show(evidence):
    print("CALLER   ACTOR     DESTINATION    TARGET    GATEWAY EGRESS TOOL")
    for case in evidence["cases"]:
        actor = case["actor_result"]
        receipt = actor["tool_result"] if actor else None
        print(f'{case["caller"]:<8} {case["team"]:<9} {case["destination"]:<14} '
              f'{case["target"]:<9} {case["gateway"]:<7} '
              f'{actor["egress"] if actor else "-":<6} {receipt["status"] if receipt else "-"}')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--anchor", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    path = args.evidence / "matrix.json"
    try:
        if args.verify:
            if args.anchor:
                raise ValueError("--verify does not accept --anchor")
            evidence = json.loads(path.read_text())
            journal = json.loads((args.evidence / "journal.json").read_text())
            namespace = journal.get("namespace") if isinstance(journal, dict) else None
            if (not isinstance(namespace, str)
                    or not re.fullmatch(r"m17-[0-9a-f]{16}", namespace)
                    or not isinstance(evidence, dict)
                    or evidence.get("namespace") != namespace):
                raise ValueError("matrix namespace does not match journal")
            verify(evidence)
        else:
            if not args.anchor:
                raise ValueError("--anchor is required")
            if path.exists() or path.is_symlink():
                raise ValueError("matrix.json already exists; use --verify")
            import cluster
            prefix, namespace = cluster.connect(args.evidence, args.anchor)
            evidence = run_matrix(prefix, namespace)
            args.evidence.mkdir(parents=True, exist_ok=True)
            with path.open("x") as output:
                output.write(json.dumps(evidence, indent=2) + "\n")
        show(evidence)
    except subprocess.TimeoutExpired:
        print("matrix: Kubernetes operation timed out", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError:
        print("matrix: Kubernetes operation failed", file=sys.stderr)
        return 1
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"matrix: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
