#!/usr/bin/env python3
"""Check retained managed-task evidence against the local M20 exercise."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text())


def lines(path, strict=False):
    result = []
    for line in path.read_text().splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            require(not strict, f"{path.name}: malformed record")
            continue
        if isinstance(item, dict):
            result.append(item)
        else:
            require(not strict, f"{path.name}: invalid record")
    return result


def verify(core):
    local = subprocess.run([sys.executable, "-B", str(Path(__file__).with_name("verify.py")),
                            str(core)], capture_output=True, text=True, timeout=120)
    require(local.returncode == 0, "local CI and access verification failed")
    managed = core / "managed"
    deployment, journal, task = (load(managed / name) for name in
                                 ("deployment.json", "journal.json", "task.json"))
    require(isinstance(deployment, dict), "invalid deployment")
    release, commit = deployment.get("release"), deployment.get("commit")
    revision, pin = deployment.get("revision"), deployment.get("initial_pin")
    session, taskid, trace, agent = (deployment.get(k) for k in
                                     ("session_id", "task_id", "trace_id", "agent"))
    require(release == "payments-17" and isinstance(commit, str)
            and re.fullmatch(r"[0-9a-f]{40}", commit), "invalid release or commit")
    require(all(isinstance(x, str) and x.strip() for x in (revision, pin, session, taskid, agent))
            and revision == pin, "deployment identity or initial pin mismatch")
    require(isinstance(trace, str) and re.fullmatch(r"[0-9a-f]{32}", trace)
            and int(trace, 16) != 0, "invalid trace id")
    require(journal.get("objects") == [] and journal.get("sessions") == []
            and "pending" in journal and journal["pending"] is None
            and isinstance(journal.get("target"), dict)
            and journal["target"].get("run") == agent, "runtime journal not clean or agent mismatch")
    ci = load(core / "ci.json")
    reviews = load(core / "reviews.json")
    recovery = [r for r in ci if r.get("stage") == "recovery"]
    review = [r for r in reviews if r.get("stage") == "recovery"]
    require(len(recovery) == len(review) == 1
            and recovery[0].get("commit") == review[0].get("commit") == commit
            and recovery[0].get("release") == review[0].get("release") == release
            and type(recovery[0].get("actual")) is int and recovery[0]["actual"] == 17
            and recovery[0].get("passed") is True and review[0].get("decision") == "approve",
            "deployment does not match recovered CI and review")
    require(task.get("id") == taskid and task.get("contextId") == session
            and task.get("status", {}).get("state") == "TASK_STATE_COMPLETED",
            "task identity or completion mismatch")
    history = task.get("history")
    require(isinstance(history, list) and len(history) == 1
            and isinstance(history[0], dict)
            and history[0].get("role") == "ROLE_USER"
            and history[0].get("contextId") == session
            and history[0].get("taskId") == taskid
            and history[0].get("parts") == [{"text": f"Review {release} commit {commit}"}],
            "stored user request mismatch")
    parts = [p for artifact in task["artifacts"] for p in artifact["parts"]]
    typed = lambda kind: [p["data"] for p in parts if isinstance(p, dict)
                          and p.get("metadata", {}).get("kagent.dev/a2a/part-type") == kind]
    calls, responses = typed("function_call"), typed("function_response")
    texts = [p["text"] for p in parts if isinstance(p, dict) and "text" in p]
    require(len(calls) == len(responses) == len(texts) == 1, "task parts not unique")
    call, response = calls[0], responses[0]
    args = call["args"]
    nonce = args.get("nonce")
    require(isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{32}", nonce)
            and args == {"release": release, "commit": commit, "nonce": nonce},
            "lookup arguments mismatch")
    callid = "call_m20_" + nonce
    require(call.get("id") == response.get("id") == callid
            and call.get("name") == response.get("name") == "lookup_release",
            "lookup identity mismatch")
    payload = response["response"]
    result = json.loads(payload["output"])
    expected = dict(release=release, commit=commit, nonce=nonce, actual=17, decision="approve")
    require(payload.get("isError", False) is False and result == expected
            and type(result.get("actual")) is int, "lookup result mismatch")
    prefix = "Received lookup record: "
    require(isinstance(texts[0], str) and texts[0].startswith(prefix)
            and json.loads(texts[0][len(prefix):]) == payload, "final answer mismatch")
    receipts = lines(managed / "fixture.log", strict=True)
    require(len(receipts) == 1, "receiver receipt missing or duplicated")
    receipt = receipts[0]
    parent = receipt.get("traceparent")
    require({k: v for k, v in receipt.items() if k != "traceparent"} == expected
            and type(receipt.get("actual")) is int
            and isinstance(parent, str)
            and re.fullmatch(r"00-" + trace + r"-[0-9a-f]{16}-[0-9a-f]{2}", parent)
            and int(parent.split("-")[2], 16) != 0, "receiver receipt mismatch")
    spans = lines(managed / "collector.log")
    matching = [s for s in spans if s.get("trace_id") == trace
                and s.get("attributes", {}).get("a2a.task.id") == taskid]
    requests = [s for s in matching if s.get("name") == "a2a.request"]
    tools = [s for s in matching if s.get("name") == "execute_tool lookup_release"]
    require(len(requests) == len(tools) == 1, "request or tool span missing or duplicated")
    for span in (requests[0], tools[0]):
        a, b, elapsed = (span.get(k) for k in
                         ("start_time_unix_nano", "end_time_unix_nano", "duration_ns"))
        require(span.get("service") == agent
                and span["attributes"].get("gen_ai.conversation.id") == session
                and all(type(x) is int for x in (a, b, elapsed))
                and 0 <= a <= b and elapsed == b - a, "span identity or duration mismatch")
    require(requests[0]["attributes"].get("a2a.task.state") == "TASK_STATE_COMPLETED"
            and tools[0]["attributes"].get("gen_ai.operation.name") == "execute_tool"
            and tools[0]["attributes"].get("gen_ai.tool.name") == "lookup_release"
            and tools[0]["attributes"].get("gen_ai.tool.call.id") == callid,
            "span attributes mismatch")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    args = parser.parse_args()
    try:
        verify(args.core)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"trace: {exc}\n")
    print("Verified recovered CI, managed task, receiver receipt and matching trace spans.")
    print("Retained evidence does not establish current deployment or production readiness.")


if __name__ == "__main__":
    main()
