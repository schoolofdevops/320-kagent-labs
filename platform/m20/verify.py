"""Verify the saved second-team exercise without making live calls."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import ci


TEAMS = {"version": 1, "teams": {
    "checkout": {"repo": "checkout", "tool": "checkout-tool", "release": "checkout-42"},
    "payments": {"repo": "payments", "tool": "payments-tool", "release": "payments-17"},
}}
STAGES = ("baseline", "failure", "recovery")


def git(repo, *args):
    env = {"PATH": os.defpath, "HOME": str(repo), "LC_ALL": "C",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                            text=True, env=env, timeout=30, check=True)
    return result.stdout.strip()


def load(path):
    return json.loads(path.read_text())


def verify(core):
    teams = load(core / "teams.json")
    if teams != TEAMS or type(teams.get("version")) is not int:
        raise ValueError("team identities do not match")
    repos = [core / name for name in ("checkout", "payments")]
    roots, common = [], []
    for repo in repos:
        if repo.is_symlink():
            raise ValueError("team repository cannot be a symlink")
        roots.append(Path(git(repo, "rev-parse", "--show-toplevel")).resolve())
        common.append(Path(git(repo, "rev-parse", "--path-format=absolute",
                               "--git-common-dir")).resolve())
        if roots[-1] != repo.resolve():
            raise ValueError("team repository is not isolated")
        if git(repo, "status", "--porcelain", "--untracked-files=all"):
            raise ValueError("team repository is not clean")
    if len(set(roots)) != 2 or len(set(common)) != 2:
        raise ValueError("team repositories are not distinct")
    checkout_value = ci.read_value(repos[0], git(repos[0], "rev-parse", "HEAD"))
    if type(checkout_value) is not int or checkout_value != 42:
        raise ValueError("checkout committed result is not 42")

    matrix_script = Path(__file__).resolve().parent.parent / "m17/matrix.py"
    result = subprocess.run([sys.executable, "-B", str(matrix_script), str(core / "access"),
                             "--verify"], capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise ValueError("M17 access matrix verification failed")
    evidence = load(core / "access/matrix.json")
    selected = []
    for target, status, release in (("payments", 200, "payments-17"),
                                     ("checkout", 403, None)):
        matches = [case for case in evidence["cases"]
                   if case.get("caller") == "payments" and case.get("team") == "payments"
                   and case.get("destination") == "payments-tool" and case.get("target") == target]
        if len(matches) != 1:
            raise ValueError("missing payments access case")
        case = matches[0]
        rid = case.get("request_id")
        receipt = {"request_id": rid, "tool": "payments-tool", "target": target,
                   "status": status, "release": release}
        actor = case.get("actor_result") or {}
        if (case.get("gateway") != "allow" or actor.get("egress") != "allow"
                or actor.get("tool_result") != receipt
                or evidence["tool_logs"]["payments"].count(receipt) != 1):
            raise ValueError("payments receipt mismatch")
        selected.append(rid)
    if selected[0] == selected[1]:
        raise ValueError("payments receipts are not distinct")

    rows, reviews = load(core / "ci.json"), load(core / "reviews.json")
    if not isinstance(rows, list) or len(rows) != 3 or not isinstance(reviews, list) or len(reviews) != 3:
        raise ValueError("expected exactly three CI and review rows")
    commits = []
    for stage, actual, passed, decision, row, review in zip(
            STAGES, (17, 18, 17), (True, False, True), ("approve", "block", "approve"),
            rows, reviews):
        if not isinstance(row, dict) or set(row) != {"stage", "commit", "release", "expected", "actual", "passed"}:
            raise ValueError("invalid CI row")
        commit = row["commit"]
        if (not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit)
                or row["stage"] != stage or row["release"] != "payments-17"
                or type(row["expected"]) is not int or row["expected"] != 17
                or type(row["actual"]) is not int or row["actual"] != actual
                or type(row["passed"]) is not bool or row["passed"] != passed):
            raise ValueError("CI row does not match the exercise")
        observed = ci.read_value(repos[1], commit)
        if type(observed) is not int or observed != actual:
            raise ValueError("committed test result differs from CI evidence")
        expected_review = dict(stage=stage, commit=commit, release="payments-17",
                               decision=decision, request_id=selected[0])
        if review != expected_review:
            raise ValueError("review does not match CI and access evidence")
        commits.append(commit)
    if len(set(commits)) != 3 or git(repos[1], "rev-parse", "HEAD") != commits[2]:
        raise ValueError("commit identities or HEAD do not match")
    for parent, child in zip(commits, commits[1:]):
        if git(repos[1], "rev-list", "--parents", "-n", "1", child).split() != [child, parent]:
            raise ValueError("commits are not linear")
    if git(repos[1], "rev-parse", commits[0] + "^{tree}") != git(repos[1], "rev-parse", commits[2] + "^{tree}"):
        raise ValueError("recovered tree differs from baseline")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("core", type=Path)
    args = parser.parse_args()
    try:
        verify(args.core)
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"verify: {exc}", file=sys.stderr)
        return 1
    print("Passed: isolated teams, access receipts, committed CI results and linked reviews.")
    print("This offline evidence does not establish production readiness.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
