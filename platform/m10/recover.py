#!/usr/bin/env python3
"""Recover only objects and a Session recorded by one interrupted M10 run."""
import argparse
import json
import re
import select
import subprocess
import sys
import time
from pathlib import Path

from managed import delete_options


def wait_forward(stream, port, timeout=30):
    ready, _, _ = select.select([stream], [], [], timeout)
    if not ready:
        raise TimeoutError("controller port-forward timed out")
    # Read bytes rather than readline: a partial line must not block indefinitely.
    import os
    line = os.read(stream.fileno(), 4096).decode(errors="replace")
    if f"Forwarding from 127.0.0.1:{port} " not in line:
        raise RuntimeError("could not establish a fresh controller port-forward")


def validate_receipt(receipt, target, saved, cluster_uid, agent_uid):
    if (receipt != {"target": target, "session": saved, "state": "RUNTIME_STATE_DELETED"}
            or target.get("clusterUID") != cluster_uid or not cluster_uid
            or saved["agent"].get("uid") != agent_uid
            or saved["agent"].get("ref") != {"name": target["run"], "namespace": "kagent"}
            or not re.fullmatch(r"m10-[0-9a-f]{16}", target["run"])
            or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", saved["id"])):
        raise ValueError("recovery receipt identity mismatch")


def owned_options(text, name, uid):
    if not text.strip():
        return None
    return delete_options(json.loads(text), name, uid)


def validate_identity(target, cluster_uid, saved, current, agent, agent_uid):
    name = target["run"]
    if (not re.fullmatch(r"m10-[0-9a-f]{16}", name)
            or not re.fullmatch(r"kind-[a-z0-9][a-z0-9.-]*", target["context"])
            or not cluster_uid or cluster_uid != target["clusterUID"]):
        raise ValueError("cluster or run identity mismatch")
    if (not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", saved["id"])
            or current["id"] != saved["id"]
            or current["agent"] != saved["agent"]
            or saved["agent"].get("ref") != {"name": name, "namespace": "kagent"}
            or saved["agent"].get("uid") != agent_uid):
        raise ValueError("Session identity mismatch")
    delete_options(agent, name, agent_uid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("evidence")
    parser.add_argument("--port", type=int, default=18090)
    parser.add_argument("--force", action="store_true", help="stop the recorded active Session")
    args = parser.parse_args()
    out = Path(args.evidence).resolve(strict=True)
    target = json.loads((out / "target.json").read_text())
    saved = json.loads((out / "session.json").read_text())["session"]
    owned = json.loads((out / "owned.json").read_text())
    if len(owned) != 6 or len({kind for kind, _ in owned}) != 6:
        raise ValueError("incomplete ownership record; manual investigation required")
    uid_by_kind = dict(owned)
    kinds = {"ConfigMap": ("/api/v1", "configmaps"), "Secret": ("/api/v1", "secrets"),
             "Service": ("/api/v1", "services"), "Deployment": ("/apis/apps/v1", "deployments"),
             "ModelConfig": ("/apis/api.kagent.dev/v1alpha3", "modelconfigs"),
             "Agent": ("/apis/api.kagent.dev/v1alpha3", "agents")}
    if set(uid_by_kind) != set(kinds) or not 1024 <= args.port <= 65535:
        raise ValueError("invalid ownership record or port")
    base = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)),
            "--context", target["context"]]
    k = base + ["-n", "kagent"]
    def run(command, **kwargs):
        return subprocess.run(command, check=True, capture_output=True, text=True,
                              timeout=120, **kwargs).stdout
    cluster_uid = run(base + ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"])
    agent_text = run(k + ["get", "agent", target["run"], "--ignore-not-found", "-o", "json"])
    agent = json.loads(agent_text) if agent_text.strip() else None
    forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
                                    "service/kagent-controller", f"{args.port}:8083"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # The fresh port-forward reconnects after the original connection was lost.
        wait_forward(forward.stdout, args.port)
        api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}",
               "--gateway-url", f"http://127.0.0.1:{args.port}", "-n", "kagent", "-o", "json"]
        receipt_path = out / "recovery-receipt.json"
        if receipt_path.exists():
            receipt = json.loads(receipt_path.read_text())
            validate_receipt(receipt, target, saved, cluster_uid, uid_by_kind["Agent"])
            if agent is not None:
                delete_options(agent, target["run"], uid_by_kind["Agent"])
        else:
            if agent is None:
                raise ValueError("Agent missing before Session deletion")
            validate_identity(target, cluster_uid, saved, saved, agent, uid_by_kind["Agent"])
            lookup = subprocess.run(api + ["agent", "session", "get", saved["id"]],
                                    text=True, capture_output=True, timeout=60)
            if lookup.returncode == 0:
                current = json.loads(lookup.stdout)["session"]
                validate_identity(target, cluster_uid, saved, current, agent, uid_by_kind["Agent"])
                command = api + ["agent", "session", "delete", saved["id"]]
                if args.force:
                    command.append("--force")
                deleted = json.loads(run(command))["session"]
                if deleted["id"] != saved["id"] or deleted["state"] != "RUNTIME_STATE_DELETED":
                    raise ValueError("Session deletion response mismatch")
            elif not re.search(r"rpc error: code = NotFound desc =", lookup.stderr):
                raise ValueError("Session lookup failed without definitive NotFound")
        check = subprocess.run(api + ["agent", "session", "get", saved["id"]],
                               text=True, capture_output=True, timeout=60)
        if check.returncode == 0 or not re.search(r"rpc error: code = NotFound desc =", check.stderr):
            raise ValueError("Session absence not confirmed")
        receipt = {"target": target, "session": saved, "state": "RUNTIME_STATE_DELETED"}
        validate_receipt(receipt, target, saved, cluster_uid, uid_by_kind["Agent"])
        receipt_path.write_text(json.dumps(receipt) + "\n")
        receipt_path.chmod(0o600)
        for kind, uid in reversed(owned):
            text = run(k + ["get", kind.lower(), target["run"], "--ignore-not-found", "-o", "json"])
            options = owned_options(text, target["run"], uid)
            if options is None:
                continue
            prefix, plural = kinds[kind]
            path = f"{prefix}/namespaces/kagent/{plural}/{target['run']}"
            run(base + ["delete", "--raw", path, "-f", "-"], input=json.dumps(options))
            run(k + ["wait", "--for=delete", f"{kind.lower()}/{target['run']}", "--timeout=90s"])
        (out / "recovery.txt").write_text("Recorded Session and owned objects removed.\n")
        print("Recorded Session and owned objects removed.")
    finally:
        forward.terminate()
        try:
            forward.wait(timeout=10)
        except subprocess.TimeoutExpired:
            forward.kill()
            forward.wait(timeout=10)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, RuntimeError):
        print("Recovery stopped; inspect the recorded identities and controller state. No invocation was retried.",
              file=sys.stderr)
        sys.exit(1)
