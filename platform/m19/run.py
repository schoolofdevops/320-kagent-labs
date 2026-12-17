"""Run the Git-driven M19 experiment in an isolated M15 runtime."""
import argparse
import fcntl
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "m15"))
import runtime
from resources import resources


@contextmanager
def evidence_lock(directory):
    out = Path(directory).resolve(strict=True)
    fd = os.open(out, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stat = os.fstat(fd)
        if not out.is_dir() or stat.st_uid != os.getuid() or any(out.iterdir()):
            raise ValueError("evidence directory must be empty and owned")
        yield out
    finally:
        os.close(fd)


def task_nonce(task, enabled):
    texts = [part["text"] for artifact in task.get("artifacts", [])
             for part in artifact.get("parts", []) if isinstance(part.get("text"), str)]
    if not enabled:
        if texts != ["No lookup tool was offered."]:
            raise ValueError("regression task did not report the missing tool")
        return None
    prefix = "Received lookup record: "
    if len(texts) != 1 or not texts[0].startswith(prefix):
        raise ValueError("lookup task has no matching answer")
    try:
        record = json.loads(json.loads(texts[0][len(prefix):])["output"])
        nonce = record["nonce"]
        if (record["release"] != "42" or record["mode"] != "fast"
                or record["status"] != "ok" or type(record["result_count"]) is not int
                or record["result_count"] != 1
                or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce)):
            raise ValueError("lookup record mismatch")
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid lookup record") from exc
    return nonce


def parse_receipts(logs, nonces):
    receipts = []
    for line in logs.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("unparseable fixture log") from exc
        if not isinstance(item, dict):
            raise ValueError("invalid fixture receipt")
        receipts.append(item)
    if (len(nonces) != 2 or len(set(nonces)) != 2 or len(receipts) != 2
            or [r.get("nonce") for r in receipts] != nonces
            or any(r.get("release") != "42" or r.get("mode") != "fast"
                   or r.get("status") != "ok" or type(r.get("result_count")) is not int
                   or r.get("result_count") != 1 for r in receipts)):
        raise ValueError("lookup receipts mismatch")
    return receipts


def tool_patch(agent, name, uid, tools):
    runtime.delete_options(agent, name, uid)
    meta = agent["metadata"]
    version = meta.get("resourceVersion")
    if not version:
        raise ValueError("Agent has no resourceVersion")
    inline = agent["spec"]["template"]["inline"]
    op = "replace" if "tools" in inline else "add"
    return [
        {"op": "test", "path": "/metadata/uid", "value": uid},
        {"op": "test", "path": "/metadata/labels/m15-run", "value": name},
        {"op": "test", "path": "/metadata/resourceVersion", "value": version},
        {"op": op, "path": "/spec/template/inline/tools", "value": tools},
    ]


def reconciled(agent, tools, previous):
    status = agent.get("status", {})
    revision = status.get("desiredRevision")
    return (bool(revision) and revision != previous
            and status.get("latestSuccessfulRevision") == revision
            and any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in status.get("conditions", []))
            and agent.get("spec", {}).get("template", {}).get("inline", {}).get("tools", []) == tools)


def agent_get(rt):
    agent = json.loads(runtime.command(rt.base + ["-n", "kagent", "get", "agent", rt.agent, "-o", "json"]))
    runtime.delete_options(agent, rt.agent, rt.agent_uid)
    return agent


def reconcile(rt, tools, previous):
    agent = agent_get(rt)
    if agent["spec"]["template"]["inline"].get("tools", []) != tools:
        patch = tool_patch(agent, rt.agent, rt.agent_uid, tools)
        runtime.command(rt.base + ["-n", "kagent", "patch", "agent", rt.agent,
                                  "--type=json", "-p", json.dumps(patch)])
    deadline = time.monotonic() + 300
    while True:
        agent = agent_get(rt)
        if reconciled(agent, tools, previous):
            return (agent["status"]["desiredRevision"],
                    bool(agent["spec"]["template"]["inline"].get("tools", [])))
        if time.monotonic() >= deadline:
            raise TimeoutError("Agent did not reconcile to the expected tools and revision")
        time.sleep(1)


def session_pin(rt, sid):
    user = rt.session_owner(rt.sessions[sid])
    result = json.loads(runtime.command(rt.session_api(user) + ["agent", "session", "get", sid]))
    session = result["session"]
    rt._validate_session(session, sid, user)
    pin = session.get("preparedRevision")
    if not isinstance(pin, str) or not pin:
        raise ValueError("Session has no prepared revision")
    return pin


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def experiment(rt, out):
    import history
    expected_tools = next(obj for obj in resources(rt.agent) if obj["kind"] == "Agent")["spec"]["template"]["inline"]["tools"]
    stages, nonces, previous = [], [], None
    expected = [("baseline", True), ("regression", False), ("rollback", True)]
    revisions = iter(history.revisions(out / "repo"))
    for stage, enabled in expected:
        name, commit, flag = next(revisions)
        if name != stage or flag is not enabled or not isinstance(commit, str) or not commit:
            raise ValueError("unexpected Git history")
        revision, live_enabled = reconcile(rt, expected_tools if flag else [], previous)
        sid = rt.create_session()
        if any(row["session_id"] == sid for row in stages):
            raise ValueError("Session reused")
        pin = session_pin(rt, sid)
        if pin != revision:
            raise ValueError("Session pin does not match reconciled revision")
        task = rt.send(sid, "Look up release 42. mode=fast")
        if not task.get("id") or any(row["task_id"] == task["id"] for row in stages):
            raise ValueError("task ID missing or reused")
        save(out / (stage + "-task.json"), task)
        nonce = task_nonce(task, flag)
        if nonce is not None:
            nonces.append(nonce)
        stages.append({"stage": stage, "commit": commit, "enabled": flag,
                       "live_enabled": live_enabled, "initial_pin": pin,
                       "revision": revision, "session_id": sid, "task_id": task["id"]})
        previous = revision
    try:
        next(revisions)
        raise ValueError("unexpected extra Git stage")
    except StopIteration:
        pass
    for row in stages:
        row["final_pin"] = session_pin(rt, row["session_id"])
        if row["final_pin"] != row["revision"] or row["initial_pin"] != row["revision"]:
            raise ValueError("Session pin changed after rollback")
    receipts = parse_receipts(rt.logs(), nonces)
    save(out / "stages.json", stages)
    save(out / "receipts.json", receipts)
    print("stage       enabled  revision       session")
    for row in stages:
        print(f'{row["stage"]:<11} {str(row["enabled"]):<8} {row["revision"][:12]:<14} {row["session_id"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18129)
    args = parser.parse_args()
    with evidence_lock(args.evidence) as out:
        with runtime.runtime(args.kubeconfig, args.context, args.anchor, out, args.port) as rt:
            experiment(rt, out)


if __name__ == "__main__":
    main()
