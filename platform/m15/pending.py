#!/usr/bin/env python3
"""Preview or explicitly journal a confirmed pending creation; then run recover.py.

This does not establish that an unjournalled Session was created by the
pending request. The operator must investigate that independently before
confirming. No resources or Sessions are created or deleted here.
"""
import argparse
import fcntl
import json
import os
import re
import select
import subprocess
import tempfile
from pathlib import Path

import recover
import runtime


def record(out, state, item, confirm, *, runner_stopped=False):
    ident = item.get("uid") or item.get("id")
    if confirm is None:
        return
    if not ident or confirm != ident:
        raise ValueError("confirmation mismatch")
    if not runner_stopped:
        raise ValueError("stop the original runner before confirmation")
    if state["pending"]["type"] == "session" and item.get("request") != state["pending"]["request"]:
        raise ValueError("Session request correlation mismatch")
    path = out / "journal.json"
    fd = os.open(out / ".pending.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if json.loads(path.read_text()) != state:
            raise ValueError("journal changed")
        updated = dict(state)
        key = "objects" if state["pending"]["type"] == "object" else "sessions"
        updated[key] = state[key] + [item]
        updated["pending"] = None
        instance = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
        instance.out, instance.target = out, updated["target"]
        instance.objects = updated["objects"]
        instance.sessions = {s["id"]: s for s in updated["sessions"]}
        instance.pending = None
        instance._save()
    finally:
        os.close(fd)


def validate_state(out):
    state = json.loads((out / "journal.json").read_text())
    intent = state["pending"]
    if not isinstance(intent, dict) or intent.get("type") not in ("object", "session"):
        raise ValueError("unknown pending intent")
    # Reuse the ordinary recovery validator without weakening its pending guard.
    checked = dict(state, pending=None)
    with tempfile.TemporaryDirectory(prefix="m15-state-") as tmp:
        (Path(tmp) / "journal.json").write_text(json.dumps(checked))
        recover.load_state(Path(tmp), state["target"])
    name = state["target"]["run"]
    if intent["type"] == "object":
        if (set(intent) != {"type", "kind", "name", "marker"} or intent["kind"] not in runtime.KINDS
                or not isinstance(intent["marker"], str) or not re.fullmatch(r"[0-9a-f]{64}", intent["marker"])
                or intent["name"] != name or any(o["kind"] == intent["kind"] for o in state["objects"])):
            raise ValueError("invalid object intent")
    else:
        if set(intent) != {"type", "request"}:
            raise ValueError("invalid session intent")
        runtime.session_user(name, intent["request"])
        if any(s.get("request") == intent["request"] for s in state["sessions"]):
            raise ValueError("session request already journalled")
    return state


def find_object(base, state, kind, uid=None, marker=None):
    name = state["target"]["run"]
    obj = json.loads(runtime.command(base + ["-n", "kagent", "get", kind.lower(), name, "-o", "json"]))
    actual = obj["metadata"]["uid"]
    if not isinstance(actual, str) or not actual or obj.get("kind") != kind:
        raise ValueError("invalid object")
    runtime.delete_options(obj, name, uid if uid is not None else actual)
    if marker is not None and obj["metadata"].get("annotations", {}).get(runtime.CREATE_MARKER) != marker:
        raise ValueError("object creation marker mismatch")
    return {"kind": kind, "name": name, "uid": actual}


def select_session(api, state):
    target = state["target"]
    request = state["pending"]["request"]
    user = runtime.session_user(target["run"], request)
    agent = next((o for o in state["objects"] if o["kind"] == "Agent"), None)
    if not agent:
        raise ValueError("missing agent")
    listing = json.loads(runtime.command(api + ["agent", "session", "list", "--page-size", "100"]))
    page = listing.get("page") if isinstance(listing, dict) else None
    if (not isinstance(listing, dict) or not isinstance(listing.get("sessions"), list)
            or not isinstance(page, dict) or set(page) - {"nextPageToken"}
            or ("nextPageToken" in page and page["nextPageToken"] != "")
            or "nextPageToken" in listing or "next_page_token" in listing
            or len(listing["sessions"]) >= 100):
        raise ValueError("incomplete session listing")
    known = {s["id"] for s in state["sessions"]}
    candidates = []
    for entry in listing["sessions"]:
        sid = entry["id"]
        if not isinstance(sid, str) or not re.fullmatch(
                r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", sid):
            raise ValueError("invalid session listing")
        if sid not in known:
            candidates.append(sid)
    if len(candidates) != 1:
        raise ValueError("ambiguous session")
    sid = candidates[0]
    session = json.loads(runtime.command(api + ["agent", "session", "get", sid]))["session"]
    identity = {"ref": {"name": target["run"], "namespace": "kagent"}, "uid": agent["uid"]}
    if (session.get("id") != sid or session.get("agent") != identity
            or session.get("creator") != user):
        raise ValueError("session identity mismatch")
    return {"id": sid, "agent": identity, "request": request}


def find_session(base, port, state):
    target = state["target"]
    api = ["kagent", "--api-url", f"http://127.0.0.1:{port}", "--gateway-url",
                     f"http://127.0.0.1:{port}", "--user-id",
                     runtime.session_user(target["run"], state["pending"]["request"]),
                     "-n", "kagent", "-o", "json"]
    forward = subprocess.Popen(base + ["-n", "kagent", "port-forward", "--address", "127.0.0.1",
        "service/kagent-controller", f"{port}:8083"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        ready, _, _ = select.select([forward.stdout], [], [], 30)
        if not ready or f"Forwarding from 127.0.0.1:{port} ".encode() not in os.read(forward.stdout.fileno(), 4096):
            raise ValueError("port-forward readiness unconfirmed")
        return select_session(api, state)
    finally:
        forward.terminate()
        try:
            forward.wait(timeout=10)
        except subprocess.TimeoutExpired:
            forward.kill()
            forward.wait(timeout=10)
        forward.stdout.close()


def verify_cluster(caller, base):
    for query in (["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
                  ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]):
        value = runtime.command(caller + query)
        if not value or value != runtime.command(base + query):
            raise ValueError("cluster identity mismatch")
    return value


def print_preview_proof(state, item):
    intent = state["pending"]
    if intent["type"] == "object":
        print(f"GET annotation matched journal pending marker: {intent['marker']}")
        print(f"GET object kind: {intent['kind']}; name: {intent['name']}; UID: {item['uid']}")
    else:
        request = intent["request"]
        creator = runtime.session_user(state["target"]["run"], request)
        print(f"GET creator matched journal pending request {request}: {creator}")
        print(f"GET Agent name: {item['agent']['ref']['name']}; UID: {item['agent']['uid']} (matched journal Agent)")
        print("The synthetic user partitions data; it is not authentication.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18118)
    parser.add_argument("--confirm")
    parser.add_argument("--runner-stopped", action="store_true",
                        help="attest that the original runner has stopped before confirming")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("invalid port")
    if args.confirm is not None and not args.runner_stopped:
        parser.error("stop the original runner and pass --runner-stopped before confirmation")
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid():
        raise ValueError("evidence ownership mismatch")
    state = validate_state(out)
    target = state["target"]
    recover.verify_anchor(target, args.anchor, target["clusterUID"])
    context = target["context"]
    if context[5:] not in runtime.command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("kind cluster not found")
    caller = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)), "--context", context]
    with tempfile.TemporaryDirectory(prefix="m15-pending-") as tmp:
        private = Path(tmp) / "config"
        private.write_text(runtime.command(["kind", "get", "kubeconfig", "--name", context[5:]]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", context]
        value = verify_cluster(caller, base)
        recover.verify_anchor(target, args.anchor, value)
        for obj in state["objects"]:
            find_object(base, state, obj["kind"], obj["uid"])
        intent = state["pending"]
        item = (find_object(base, state, intent["kind"], marker=intent["marker"]) if intent["type"] == "object"
                else find_session(base, args.port, state))
        record(out, state, item, args.confirm, runner_stopped=args.runner_stopped)
    ident = item.get("uid") or item.get("id")
    print(f"Candidate {intent['type']}: {ident}")
    if args.confirm is None:
        print_preview_proof(state, item)
        print("Preview only. A candidate does not prove which request created it.")
        print("Stop the original runner and independently verify the candidate, then rerun with --runner-stopped --confirm ID.")
    else:
        print("Journal updated. Run ordinary recover.py with this evidence and anchor.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit("Reconciliation stopped; inspect identities. No task was sent.")
