#!/usr/bin/env python3
"""Verify M19 retained Git, Session, task and receiver evidence offline."""

import argparse
import json
import re
import subprocess
from pathlib import Path

import history


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text())


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def verify(directory):
    root = Path(directory)
    repo = root / "repo"
    journal = load(root / "journal.json")
    require(journal.get("objects") == [] and journal.get("sessions") == []
            and "pending" in journal and journal["pending"] is None, "journal not clean")
    stages = load(root / "stages.json")
    require(isinstance(stages, list) and len(stages) == 3, "expected three stages")
    require([s["stage"] for s in stages] == ["baseline", "regression", "rollback"],
            "stage order mismatch")
    commits, revisions, sessions, tasks = [], [], [], []
    for i, stage in enumerate(stages):
        name = stage["stage"]
        commit = stage["commit"]
        require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit),
                f"{name}: invalid full commit hash")
        require(git(repo, "rev-parse", "--verify", commit + "^{commit}") == commit,
                f"{name}: commit mismatch")
        parents = git(repo, "rev-list", "--parents", "-n", "1", commit).split()
        if i:
            require(parents == [commit, commits[-1]], f"{name}: not a linear adjacent commit")
        commits.append(commit)
        enabled = stage["enabled"]
        require(type(enabled) is bool and enabled is (i != 1)
                and history.read(repo, commit) is enabled, f"{name}: Git configuration mismatch")
        require(type(stage.get("live_enabled")) is bool and stage["live_enabled"] is enabled,
                f"{name}: live configuration mismatch")
        revision, session, task_id = (stage[k] for k in ("revision", "session_id", "task_id"))
        require(all(isinstance(x, str) and x.strip() for x in (revision, session, task_id)),
                f"{name}: missing revision, Session or task")
        require(stage.get("initial_pin") == revision == stage.get("final_pin"),
                f"{name}: Session pin mismatch or changed")
        require(not revisions or revision != revisions[-1], f"{name}: revision did not change")
        require(session not in sessions and task_id not in tasks, f"{name}: reused Session or task")
        revisions.append(revision)
        sessions.append(session)
        tasks.append(task_id)
    require(git(repo, "rev-parse", commits[0] + "^{tree}") ==
            git(repo, "rev-parse", commits[2] + "^{tree}"), "rollback tree differs from baseline")
    receipts = load(root / "receipts.json")
    require(isinstance(receipts, list) and len(receipts) == 2
            and all(isinstance(r, dict) for r in receipts), "expected exactly two receipts")
    seen = set()
    for i, stage in enumerate(stages):
        name = stage["stage"]
        task = load(root / f"{name}-task.json")
        require(task.get("id") == stage["task_id"] and task.get("contextId") == stage["session_id"]
                and task.get("status", {}).get("state") == "TASK_STATE_COMPLETED",
                f"{name}: task identity or completion mismatch")
        parts = [p for artifact in task["artifacts"] for p in artifact["parts"]]
        texts = [p["text"] for p in parts if "text" in p]
        calls = [p["data"] for p in parts if p.get("metadata", {}).get("kagent.dev/a2a/part-type") == "function_call"]
        responses = [p["data"] for p in parts if p.get("metadata", {}).get("kagent.dev/a2a/part-type") == "function_response"]
        if i == 1:
            require(texts == ["No lookup tool was offered."] and not calls and not responses,
                    "regression: unexpected task result or tool call")
            continue
        require(len(calls) == len(responses) == len(texts) == 1, f"{name}: task parts mismatch")
        call, response = calls[0], responses[0]
        nonce = call["args"]["nonce"]
        require(isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{32}", nonce)
                and nonce not in seen, f"{name}: invalid or repeated nonce")
        seen.add(nonce)
        expected = {"release": "42", "nonce": nonce, "mode": "fast", "status": "ok", "result_count": 1}
        require(call.get("name") == response.get("name") == "lookup_release"
                and call.get("id") == response.get("id") == "call_m15_" + nonce
                and call["args"] == {"release": "42", "nonce": nonce, "mode": "fast"},
                f"{name}: tool call mismatch")
        payload = response["response"]
        output = json.loads(payload["output"])
        require(payload.get("isError", False) is False and output == expected
                and type(output.get("result_count")) is int,
                f"{name}: tool response mismatch")
        prefix = "Received lookup record: "
        require(texts[0].startswith(prefix) and json.loads(texts[0][len(prefix):]) == payload,
                f"{name}: final answer mismatch")
        matches = [r for r in receipts if r.get("nonce") == nonce]
        require(len(matches) == 1 and all(k in matches[0] and matches[0][k] == v
                and type(matches[0][k]) is type(v) for k, v in expected.items()),
                f"{name}: receiver receipt mismatch")
    require({r.get("nonce") for r in receipts} == seen, "unmatched receiver receipt")
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence")
    args = parser.parse_args()
    try:
        stages = verify(args.evidence)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")
    for stage in stages:
        print(f"{stage['stage']}: commit {stage['commit']} enabled={stage['enabled']} "
              f"revision={stage['revision']} session={stage['session_id']}")
    print("Git tree, retained Session pins, completed tasks and receiver receipts verified offline.")
    print("Retained evidence is not an independent live read of the current deployment.")


if __name__ == "__main__":
    main()
