"""Validate captured M7 evidence; missing or inconsistent evidence fails."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path


def require(condition):
    if not condition:
        raise ValueError("evidence validation failed")


def check(root):
    def load(name):
        return json.loads((root / name).read_text())

    local = load("local.json")
    require(local == {"decision": "hold", "reasons": ["tests failed"], "release": "checkout-v2"})
    session = load("session.json")["session"]["id"]
    task = load("invoke.json")["task"]
    saved = load("get.json")["result"]
    require(task["id"] == saved["id"])
    require(task["contextId"] == saved["contextId"] == session)
    for item in (task, saved):
        require(item["status"]["state"] == "TASK_STATE_COMPLETED")
        require(json.loads(item["artifacts"][0]["parts"][0]["text"]) == local)
    broken, recovered = load("broken.json"), load("recovered.json")
    for agent, state in ((broken, "False"), (recovered, "True")):
        metadata = agent["metadata"]
        require(agent["kind"] == "Agent" and metadata["name"] == "m7-readiness" and metadata["namespace"] == "kagent")
        require(any(c["type"] == "Ready" and c["status"] == state and c["observedGeneration"] == metadata["generation"] for c in agent["status"]["conditions"]))
    require(recovered["status"]["observedGeneration"] == recovered["metadata"]["generation"])
    uid = broken["metadata"]["uid"]
    require(isinstance(uid, str) and bool(uid.strip()) and uid == recovered["metadata"]["uid"])
    old, new = broken["status"]["desiredRevision"], recovered["status"]["desiredRevision"]
    require(isinstance(old, str) and re.fullmatch(r"[0-9a-f]{64}", old) is not None)
    require(isinstance(new, str) and re.fullmatch(r"[0-9a-f]{64}", new) is not None)
    require(old != new and new == recovered["status"]["latestSuccessfulRevision"])
    probe = load("probe.json")
    require(probe["template"] == "m7-readiness-" + load("broken.json")["status"]["desiredRevision"][:12])
    require(probe["boundary"] == (root / "readiness-boundary.txt").read_text().strip())
    when = datetime.fromisoformat(probe["time"].replace("Z", "+00:00"))
    boundary = datetime.fromisoformat(probe["boundary"].replace("Z", "+00:00"))
    require(when.tzinfo is not None and boundary.tzinfo is not None and when >= boundary)
    require("8081/readyz" in probe["err"] and "connection refused" in probe["err"])
    try:
        deleted = load("deleted.json")["session"]
        require(deleted["id"] == session and deleted["state"] == "RUNTIME_STATE_DELETED")
    except (OSError, ValueError, KeyError, AssertionError):
        require(load("reconciled.json") == {"id": session, "reason": "delete-and-read-notfound"})
        require("code = NotFound" in (root / "delete-error.txt").read_text())
    require("code = NotFound" in (root / "notfound.txt").read_text())
    require((root / "cleanup.txt").read_text().strip() == "M7 cleanup verified")
    require((root / "substrate-reset.txt").read_text().strip() == "M7 Actors and ActorTemplates absent")


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]))
    except (OSError, ValueError, KeyError, IndexError, AssertionError) as exc:
        print(f"FAIL: M7 evidence incomplete or inconsistent: {exc}")
        sys.exit(1)
    print("PASS: local, managed, readiness, and cleanup evidence")
