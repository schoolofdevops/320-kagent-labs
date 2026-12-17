#!/usr/bin/env python3
"""Recover recorded M12 resources without submitting or retrying a task."""
import argparse
import json
import os
import re
import select
import subprocess
import tempfile
from pathlib import Path

from managed import definitive_not_found, delete_options, validate_deletion, validate_recovery
from run import KINDS, PORT, command, raw_delete, stop_forward, verify_cluster_uid


def wait_forward(stream, port, timeout=30):
    ready, _, _ = select.select([stream], [], [], timeout)
    if not ready:
        raise TimeoutError("port-forward startup timed out")
    line = os.read(stream.fileno(), 4096).decode(errors="replace")
    if f"Forwarding from 127.0.0.1:{port} " not in line:
        raise ValueError("port-forward did not report readiness")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig")
    parser.add_argument("evidence")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be non-privileged")
    out = Path(args.evidence).resolve(strict=True)
    target = json.loads((out / "target.json").read_text())
    session = json.loads((out / "session.json").read_text())["session"]
    owned = json.loads((out / "owned.json").read_text())
    by_kind = dict(owned)
    if len(owned) != len(KINDS) or set(by_kind) != set(KINDS):
        raise ValueError("incomplete ownership record; investigate manually")
    context = target["context"]
    if not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", context):
        raise ValueError("invalid recorded kind context")
    cluster = context[5:]
    if cluster not in command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("recorded kind cluster not found")
    caller = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)),
              "--context", context]
    with tempfile.TemporaryDirectory(prefix="m12-recover-") as temp:
        private = Path(temp) / "config"
        private.write_text(command(["kind", "get", "kubeconfig", "--name", cluster]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", context]
        query = ["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]
        if command(caller + query) != command(base + query):
            raise ValueError("kubeconfig server mismatch")
        uid = verify_cluster_uid(caller, base)
        validate_recovery(target, session, uid, by_kind["Agent"])
        k = base + ["-n", "kagent"]
        api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}", "--gateway-url",
               f"http://127.0.0.1:{args.port}", "--user-id", target["user"], "-n", "kagent", "-o", "json"]
        forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
                                       "service/kagent-controller", f"{args.port}:8083"],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            wait_forward(forward.stdout, args.port)
            agent_text = command(k + ["get", "agent", target["run"], "--ignore-not-found", "-o", "json"])
            receipt = out / "session-deleted.json"
            if receipt.exists():
                validate_deletion(json.loads(receipt.read_text()), session["id"])
            if agent_text:
                delete_options(json.loads(agent_text), target["run"], by_kind["Agent"])
            elif not receipt.exists():
                raise ValueError("agent missing without confirmed session deletion")
            lookup = subprocess.run(api + ["agent", "session", "get", session["id"]],
                                    text=True, capture_output=True, timeout=60)
            if lookup.returncode == 0:
                if not agent_text:
                    raise ValueError("session still exists but agent is missing")
                current = json.loads(lookup.stdout)["session"]
                if current["id"] != session["id"] or current["agent"] != session["agent"]:
                    raise ValueError("session identity changed")
                deleted = json.loads(command(api + ["agent", "session", "delete", session["id"], "--force"]))["session"]
                if deleted["id"] != session["id"] or deleted["state"] != "RUNTIME_STATE_DELETED":
                    raise ValueError("session deletion not confirmed")
            elif not definitive_not_found(lookup.returncode, lookup.stderr):
                raise ValueError("session lookup inconclusive")
            check = subprocess.run(api + ["agent", "session", "get", session["id"]],
                                   text=True, capture_output=True, timeout=60)
            if not definitive_not_found(check.returncode, check.stderr):
                raise ValueError("session absence not confirmed")
            receipt.write_text(json.dumps({"id": session["id"], "state": "RUNTIME_STATE_DELETED"}) + "\n")
            for kind, object_uid in reversed(owned):
                text = command(k + ["get", kind.lower(), target["run"], "--ignore-not-found", "-o", "json"])
                if not text:
                    continue
                options = delete_options(json.loads(text), target["run"], object_uid)
                prefix, plural = KINDS[kind]
                raw_delete(base, f"{prefix}/namespaces/kagent/{plural}/{target['run']}", options)
                command(k + ["wait", "--for=delete", f"{kind.lower()}/{target['run']}", "--timeout=90s"])
            print("Recorded Session absent; owned objects removed by UID. No task sent.")
        finally:
            stop_forward(forward)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Recovery stopped; inspect recorded identities. No task was sent.")
