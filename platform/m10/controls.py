#!/usr/bin/env python3
"""Run independent synthetic gateway controls in a disposable kind cluster."""
import argparse
import json
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from managed import delete_options, resources

HERE = Path(__file__).resolve().parent


def denial_proved(before, after):
    def count(events):
        return sum(event.get("source") == "receiver-denied" for event in events)
    return (after[:len(before)] == before and count(before) == 1 and count(after) == count(before)
            and {"source": "gateway", "path": "/denied/v1/messages",
                 "forwarded": False, "destination": "second"} in after[len(before):])


def recovery_proved(before, after):
    return (after[:len(before)] == before and
            {"source": "receiver-allowed", "path": "/v1/messages",
             "credential_valid": True} in after[len(before):])


def pod_identity(data):
    pods = data["items"]
    if len(pods) != 1:
        raise ValueError("expected exactly one fixture Pod")
    pod = pods[0]
    statuses = [s for s in pod["status"]["containerStatuses"] if s["name"] == "fixture"]
    if (len(statuses) != 1 or not statuses[0]["ready"] or not statuses[0].get("containerID")
            or not pod["metadata"].get("uid") or not pod["metadata"].get("name")):
        raise ValueError("fixture container is not ready")
    return (pod["metadata"]["name"], pod["metadata"]["uid"], statuses[0]["containerID"])


def snapshot(run, k, name, expected):
    def identity():
        return pod_identity(json.loads(run(k + ["get", "pods", "-l", "m10-run=" + name, "-o", "json"])))
    if identity() != expected:
        raise ValueError("fixture Pod or container changed")
    log = run(k + ["logs", "pod/" + expected[0], "-c", "fixture"])
    if identity() != expected:
        raise ValueError("fixture Pod or container changed during capture")
    return log, [json.loads(line) for line in log.splitlines() if line.startswith("{")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence", help="new empty private directory")
    args = parser.parse_args()
    if not re.fullmatch(r"kind-[a-z0-9][a-z0-9.-]*", args.context):
        parser.error("expected a disposable kind context")
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or any(out.iterdir()):
        parser.error("evidence must be an empty directory")
    out.chmod(0o700)
    caller = ["kubectl", "--kubeconfig", str(Path(args.kubeconfig).resolve(strict=True)),
              "--context", args.context]
    def run(command, **kwargs):
        return subprocess.run(command, check=True, capture_output=True, text=True,
                              timeout=210, **kwargs).stdout
    name = "m10-" + secrets.token_hex(8)
    owned = []
    unknown = False
    with tempfile.TemporaryDirectory(prefix="m10-control-kind-") as private:
        config = Path(private) / "kubeconfig"
        config.write_text(run(["kind", "get", "kubeconfig", "--name", args.context[5:]]))
        config.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(config), "--context", args.context]
        k = base + ["-n", "kagent"]
        query = ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]
        uid = run(caller + query)
        if not uid or uid != run(base + query):
            raise ValueError("cluster identity mismatch")
        (out / "target.json").write_text(json.dumps({"context": args.context, "clusterUID": uid,
                                                       "run": name}) + "\n")
        objects = resources(name, "python:3.12.10-alpine", (HERE / "gateway.py").read_text())
        objects = [o for o in objects if o["kind"] in ("ConfigMap", "Service", "Deployment")]
        kinds = {"ConfigMap": ("/api/v1", "configmaps"), "Service": ("/api/v1", "services"),
                 "Deployment": ("/apis/apps/v1", "deployments")}
        probe = ("import http.client,sys;"
                 "c=http.client.HTTPConnection('127.0.0.1',int(sys.argv[1]),timeout=5);"
                 "c.request('POST',sys.argv[2],b'{}',{'x-api-key':sys.argv[3]});"
                 "r=c.getresponse();r.read();print(r.status)")
        try:
            for obj in objects:
                unknown = True
                created = json.loads(run(k + ["create", "-f", "-", "-o", "json"], input=json.dumps(obj)))
                owned.append((obj["kind"], created["metadata"]["uid"]))
                unknown = False
                (out / "owned.json").write_text(json.dumps(owned) + "\n")
            run(k + ["rollout", "status", "deployment/" + name, "--timeout=180s"])
            identity = pod_identity(json.loads(run(k + ["get", "pods", "-l", "m10-run=" + name, "-o", "json"])))
            captures = {}
            for label, port, path, key, expected in (
                ("direct", 8082, "/v1/messages", "m10-synthetic-key", "200"),
                ("reject", 8080, "/v1/messages", "m10-invalid-key", "401"),
                ("deny", 8080, "/denied/v1/messages", "m10-synthetic-key", "403"),
                ("recover", 8080, "/v1/messages", "m10-synthetic-key", "200"),
            ):
                snapshot(run, k, name, identity)
                status = run(k + ["exec", "pod/" + identity[0], "-c", "fixture", "--", "python3", "-c", probe,
                                  str(port), path, key]).strip()
                if status != expected:
                    raise ValueError("unexpected control response")
                log, captures[label] = snapshot(run, k, name, identity)
                (out / (label + ".log")).write_text(log)
                print(f"{label}: HTTP {status}", flush=True)
            if not denial_proved(captures["reject"], captures["deny"]):
                raise ValueError("gateway refusal evidence incomplete")
            if ({"source": "receiver-allowed", "path": "/v1/messages",
                 "credential_valid": False} not in captures["reject"][len(captures["direct"]):]
                    or not recovery_proved(captures["deny"], captures["recover"])):
                raise ValueError("receiver credential evidence incomplete")
            print("gateway refusal and receiver evidence verified", flush=True)
        finally:
            if unknown:
                print("Creation outcome unknown; inspect the recorded run before cleanup.", file=sys.stderr)
            else:
                for kind, obj_uid in reversed(owned):
                    obj = json.loads(run(k + ["get", kind.lower(), name, "-o", "json"]))
                    options = delete_options(obj, name, obj_uid)
                    prefix, plural = kinds[kind]
                    run(base + ["delete", "--raw", f"{prefix}/namespaces/kagent/{plural}/{name}",
                                "-f", "-"], input=json.dumps(options))
                    run(k + ["wait", "--for=delete", f"{kind.lower()}/{name}", "--timeout=90s"])
                (out / "cleanup.txt").write_text("Owned fixture cleanup verified.\n")
                print("owned fixture cleanup verified", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("M10 controls stopped; inspect the private evidence and owned resources.", file=sys.stderr)
        sys.exit(1)
