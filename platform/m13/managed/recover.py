#!/usr/bin/env python3
"""Recover a recorded M13 run without submitting or retrying a task."""
import argparse
import json
import os
import re
import select
import subprocess
import tempfile
from pathlib import Path

from journal import Journal
from resources import resources
from run import KINDS, command, delete_options, validate_anchor


def not_found(result):
    return result.returncode != 0 and bool(re.fullmatch(
        r"(?:Error: (?:get Session: )?)?rpc error: code = NotFound desc = [^\r\n]+\s*",
        result.stderr))


class Backend:
    def __init__(self, base, api, out, target):
        self.base, self.api, self.out, self.target = base, api, Path(out), target

    def validate(self, state):
        target = self.target
        run = target.get("run", "")
        if (not re.fullmatch(r"m13-[0-9a-f]{16}", run)
                or target.get("user") != run + "@example.invalid"
                or not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", target.get("context", ""))
                or target["context"] in ("kind-kind", "kind-agenthub")
                or not isinstance(target.get("clusterUID"), str) or not target["clusterUID"]
                or state.get("target") != target):
            raise ValueError("target identity mismatch")
        expected = [(o["kind"], o["metadata"]["name"]) for o in resources(run)]
        objects = state["objects"]
        if not isinstance(objects, list) or len(objects) > len(expected):
            raise ValueError("invalid ownership record")
        for item, pair in zip(objects, expected):
            if ((item.get("kind"), item.get("name")) != pair
                    or not isinstance(item.get("uid"), str) or not item["uid"]):
                raise ValueError("object ownership mismatch")
        sessions = state["sessions"]
        if not isinstance(sessions, list) or len(sessions) > 2:
            raise ValueError("invalid session record")
        ids = set()
        for session, suffix in zip(sessions, ("parent", "remote")):
            name = f"{run}-{suffix}"
            agent = session.get("agent", {})
            sid = session.get("id", "")
            owned = next((o for o in objects if o["kind"] == "Agent" and o["name"] == name), None)
            if (session.get("name") != name or not isinstance(agent, dict)
                    or agent.get("ref") != {"name": name, "namespace": "kagent"}
                    or not owned or agent.get("uid") != owned["uid"]
                    or not isinstance(sid, str)
                    or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", sid)
                    or sid in ids or ("absent" in session and session["absent"] is not True)):
                raise ValueError("session identity mismatch")
            ids.add(sid)

    def session_absent(self, session):
        result = subprocess.run(self.api + ["agent", "session", "get", session["id"]],
                                text=True, capture_output=True, timeout=60)
        if not_found(result):
            return True
        if result.returncode:
            raise ValueError("session lookup inconclusive")
        current = json.loads(result.stdout)["session"]
        if current.get("id") != session["id"] or current.get("agent") != session["agent"]:
            raise ValueError("session identity changed")
        return False

    def delete_session(self, session):
        # Validate the Agent before deleting a live session.
        name = session["name"]
        text = command(self.base + ["-n", "kagent", "get", "agent", name,
                                    "--ignore-not-found", "-o", "json"])
        if not text:
            raise ValueError("agent missing while session exists")
        delete_options(json.loads(text), self.target["run"], name, session["agent"]["uid"])
        deleted = json.loads(command(self.api + ["agent", "session", "delete",
                                                 session["id"], "--force"]))["session"]
        if deleted.get("id") != session["id"] or deleted.get("state") != "RUNTIME_STATE_DELETED":
            raise ValueError("session deletion unconfirmed")

    def delete_object(self, item):
        kind, name = item["kind"], item["name"]
        k = self.base + ["-n", "kagent"]
        text = command(k + ["get", kind.lower(), name, "--ignore-not-found", "-o", "json"])
        if not text:
            return
        options = delete_options(json.loads(text), self.target["run"], name, item["uid"])
        prefix, plural = KINDS[kind]
        command(self.base + ["delete", "--raw", f"{prefix}/namespaces/kagent/{plural}/{name}",
                             "-f", "-"], json.dumps(options))
        command(k + ["wait", "--for=delete", f"{kind.lower()}/{name}", "--timeout=90s"],
                timeout=120)


def cleanup(journal, backend):
    state = journal.read()
    if state["pending"] is not None:
        raise ValueError("unknown creation outcome; investigate manually")
    if hasattr(backend, "validate"):
        backend.validate(state)
    for session in reversed(state["sessions"]):
        if not backend.session_absent(session):
            backend.delete_session(session)
        if not backend.session_absent(session):
            raise ValueError("session absence unconfirmed")
        session["absent"] = True
        journal.write(state)
    for item in reversed(state["objects"]):
        backend.delete_object(item)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18096)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("invalid port")
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid():
        raise ValueError("evidence directory ownership mismatch")
    target = json.loads((out / "target.json").read_text())
    journal = Journal(out / "journal.json")
    state = journal.read()
    backend = Backend([], [], out, target)
    if state["pending"] is not None:
        raise ValueError("unknown creation outcome")
    backend.validate(state)
    anchor_path = Path(args.anchor).resolve(strict=True)
    if str(anchor_path) != target.get("anchor"):
        raise ValueError("anchor path mismatch")
    context = target["context"]
    cluster = context[5:]
    if cluster not in command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("kind cluster not found")
    caller = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)),
              "--context", context]
    with tempfile.TemporaryDirectory(prefix="m13-recover-") as temp:
        private = Path(temp) / "config"
        private.write_text(command(["kind", "get", "kubeconfig", "--name", cluster]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", context]
        queries = (["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
                   ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"])
        for query in queries:
            value = command(caller + query)
            if not value or value != command(base + query):
                raise ValueError("cluster identity mismatch")
        if value != target["clusterUID"]:
            raise ValueError("recorded cluster UID mismatch")
        validate_anchor(json.loads(anchor_path.read_text()), context, value)
        api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}", "--gateway-url",
               f"http://127.0.0.1:{args.port}", "--user-id", target["user"],
               "-n", "kagent", "-o", "json"]
        backend = Backend(base, api, out, target)
        if not state["sessions"]:
            cleanup(journal, backend)
            return
        forward = subprocess.Popen(base + ["-n", "kagent", "port-forward", "--address", "127.0.0.1",
                                           "service/kagent-controller", f"{args.port}:8083"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            ready, _, _ = select.select([forward.stdout], [], [], 30)
            if not ready or f"Forwarding from 127.0.0.1:{args.port} ".encode() not in os.read(forward.stdout.fileno(), 4096):
                raise ValueError("port-forward readiness unconfirmed")
            cleanup(journal, backend)
        finally:
            forward.terminate()
            try:
                forward.wait(timeout=10)
            except subprocess.TimeoutExpired:
                forward.kill()
                forward.wait(timeout=10)
            forward.stdout.close()
    print("Recorded sessions absent and owned objects removed. No task sent.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"Recovery stopped: {exc}. No task was sent.")
