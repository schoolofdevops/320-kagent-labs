#!/usr/bin/env python3
"""Clean up a recorded M14 runtime without creating or sending work."""
import argparse
import json
import os
import re
import select
import subprocess
import tempfile
from pathlib import Path

from workload import runtime


def load_state(out, target):
    state = json.loads((out / "journal.json").read_text())
    if state["pending"] is not None or state["target"] != target:
        raise ValueError("pending intent or target mismatch")
    name = target["run"]
    if (not isinstance(name, str) or not re.fullmatch(r"m14-[0-9a-f]{16}", name)
            or target["user"] != name + "@example.invalid"
            or not isinstance(target["context"], str)
            or not re.fullmatch(r"kind-agenthub-[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", target["context"])
            or not isinstance(target["clusterUID"], str) or not target["clusterUID"]
            or not isinstance(target["anchor"], str) or not target["anchor"]):
        raise ValueError("invalid target")
    objects = state["objects"]
    if not isinstance(objects, list):
        raise ValueError("invalid objects")
    kinds = set()
    agent_uid = None
    for item in objects:
        kind, uid = item["kind"], item["uid"]
        if (kind not in runtime.KINDS or kind in kinds or item["name"] != name
                or not isinstance(uid, str) or not uid):
            raise ValueError("invalid object identity")
        kinds.add(kind)
        if kind == "Agent":
            agent_uid = uid
    sessions = state["sessions"]
    if not isinstance(sessions, list):
        raise ValueError("invalid sessions")
    ids = set()
    for session in sessions:
        sid = session["id"]
        if (not isinstance(sid, str)
                or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", sid)
                or sid in ids or not agent_uid
                or session["agent"] != {"ref": {"name": name, "namespace": "kagent"}, "uid": agent_uid}):
            raise ValueError("invalid session identity")
        ids.add(sid)
    if (out / "checkpoint-active.json").exists() and not sessions:
        raise ValueError("active checkpoint without recorded Session")
    return state


def verify_anchor(target, anchor, uid):
    anchor = Path(anchor).resolve()
    if str(anchor) != target["anchor"] or uid != target["clusterUID"]:
        raise ValueError("anchor or cluster identity mismatch")
    runtime.validate_anchor(json.loads(anchor.read_text()), target["context"], uid)


def cleanup(out, base, port, target, *, owned_forward=False):
    state = load_state(out, target)
    # The normal constructor saves an empty journal. Never invoke it here.
    instance = runtime.ManagedRuntime.__new__(runtime.ManagedRuntime)
    instance.base, instance.out, instance.port, instance.target = base, out, port, target
    instance.agent, instance.user = target["run"], target["user"]
    instance.objects = state["objects"]
    instance.sessions = {s["id"]: s for s in state["sessions"]}
    instance.pending = state["pending"]
    instance.agent_uid = next((o["uid"] for o in instance.objects if o["kind"] == "Agent"), None)
    instance.api = ["kagent", "--api-url", f"http://127.0.0.1:{port}", "--gateway-url",
                    f"http://127.0.0.1:{port}", "--user-id", instance.user,
                    "-n", "kagent", "-o", "json"]
    if (out / "checkpoint-active.json").exists():
        if not owned_forward or not instance.sessions:
            raise ValueError("checkpoint recovery requires an owned forward and Session")
        try:
            from resume_boundary import resume
        except ImportError as exc:
            raise ValueError("checkpoint recovery helper unavailable") from exc
        resume(instance)
        if (out / "checkpoint-active.json").exists():
            raise ValueError("checkpoint deletion unconfirmed")
    instance.cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18106)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("invalid port")
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid():
        raise ValueError("evidence ownership mismatch")
    state = json.loads((out / "journal.json").read_text())
    target = state["target"]
    state = load_state(out, target)
    verify_anchor(target, args.anchor, target["clusterUID"])
    context = target["context"]
    if context[5:] not in runtime.command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("kind cluster not found")
    caller = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)), "--context", context]
    with tempfile.TemporaryDirectory(prefix="m14-recover-") as tmp:
        private = Path(tmp) / "config"
        private.write_text(runtime.command(["kind", "get", "kubeconfig", "--name", context[5:]]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", context]
        for query in (["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
                      ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]):
            value = runtime.command(caller + query)
            if not value or value != runtime.command(base + query):
                raise ValueError("cluster identity mismatch")
        verify_anchor(target, args.anchor, value)
        if not state["sessions"]:
            cleanup(out, base, args.port, target)
        else:
            forward = subprocess.Popen(base + ["-n", "kagent", "port-forward", "--address", "127.0.0.1",
                "service/kagent-controller", f"{args.port}:8083"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                ready, _, _ = select.select([forward.stdout], [], [], 30)
                if not ready or f"Forwarding from 127.0.0.1:{args.port} ".encode() not in os.read(forward.stdout.fileno(), 4096):
                    raise ValueError("port-forward readiness unconfirmed")
                cleanup(out, base, args.port, target, owned_forward=True)
            finally:
                forward.terminate()
                try:
                    forward.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    forward.kill()
                    forward.wait(timeout=10)
                forward.stdout.close()
    print("Recorded Sessions absent and owned objects removed. No task sent.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit("Recovery stopped; inspect recorded identities. No task was sent.")
