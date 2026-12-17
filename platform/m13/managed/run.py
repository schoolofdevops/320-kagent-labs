#!/usr/bin/env python3
"""Run two managed reviewer calls with isolated, UID-guarded cleanup."""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

from resources import resources
from correlation import validate_current, validate_stage_observations
from journal import Journal

HERE = Path(__file__).resolve().parent
KINDS = {
    "ConfigMap": ("/api/v1", "configmaps"), "Secret": ("/api/v1", "secrets"),
    "Service": ("/api/v1", "services"), "Deployment": ("/apis/apps/v1", "deployments"),
    "ModelConfig": ("/apis/api.kagent.dev/v1alpha3", "modelconfigs"),
    "AgentTemplate": ("/apis/api.kagent.dev/v1alpha3", "agenttemplates"),
    "RemoteMCPServer": ("/apis/api.kagent.dev/v1alpha3", "remotemcpservers"),
    "Agent": ("/apis/api.kagent.dev/v1alpha3", "agents"),
}


def command(args, data=None, timeout=120):
    return subprocess.run(args, input=data, text=True, capture_output=True,
                          check=True, timeout=timeout).stdout


def check_tools():
    if json.loads(command(["kagent", "version"])).get("kagent_version") != "1.0.2":
        raise ValueError("kagent must be version 1.0.2")
    if not command(["kubectl-ate", "--version"]).startswith("kubectl-ate version v1.0.0 "):
        raise ValueError("kubectl-ate must be version v1.0.0")


def delete_options(obj, run, name, uid):
    meta = obj["metadata"]
    if (meta.get("name") != name or meta.get("namespace") != "kagent"
            or meta.get("uid") != uid or meta.get("labels", {}).get("m13-run") != run):
        raise ValueError("object identity changed; refuse cleanup")
    return {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}


def validate_task(task, context):
    if (not isinstance(task, dict) or not task.get("id") or task.get("contextId") != context
            or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"):
        raise ValueError("task identity or current status mismatch")
    return task


def validate_anchor(anchor, context, cluster_uid):
    run = anchor.get("run", "")
    if (not re.fullmatch(r"m12-[0-9a-f]{16}", run)
            or anchor.get("user") != run + "@example.invalid"
            or context in ("kind-kind", "kind-agenthub")
            or anchor.get("context") != context or not cluster_uid
            or anchor.get("clusterUID") != cluster_uid):
        raise ValueError("M12 cluster anchor mismatch")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def rpc(port, agent, user, method, params):
    ident = str(uuid.uuid4())
    body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/agents/kagent/{agent}", body,
        headers={"Content-Type": "application/json", "A2A-Version": "1.0", "X-User-Id": user})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=300) as response:
        result = json.load(response)
    if result.get("id") != ident or result.get("jsonrpc") != "2.0" or "error" in result:
        raise ValueError("invalid JSON-RPC result: " + json.dumps(result))
    return result["result"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("kubeconfig")
    p.add_argument("context")
    p.add_argument("evidence")
    p.add_argument("--anchor", required=True, help="retained M12 core target.json")
    p.add_argument("--port", type=int, default=18096)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    if not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", args.context):
        p.error("explicit kind context required")
    if not 1024 <= args.port <= 65535:
        p.error("invalid port")
    config = str(Path(args.kubeconfig).resolve(strict=True))
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid() or any(out.iterdir()):
        raise ValueError("evidence directory must be empty and owned")
    os.chmod(out, 0o700)
    cluster = args.context.removeprefix("kind-")
    if cluster not in command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("cluster not found")
    caller = ["kubectl", "--kubeconfig", config, "--context", args.context]
    with tempfile.TemporaryDirectory(prefix="m13-kind-") as temp:
        private = Path(temp) / "config"
        private.write_text(command(["kind", "get", "kubeconfig", "--name", cluster]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", args.context]
        for query in (["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
                      ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]):
            value = command(caller + query)
            if not value or value != command(base + query):
                raise ValueError("cluster identity mismatch")
        cluster_uid = command(base + ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"])
        anchor_path = Path(args.anchor).resolve(strict=True)
        validate_anchor(json.loads(anchor_path.read_text()), args.context, cluster_uid)
        k = base + ["-n", "kagent"]
        run = "m13-" + secrets.token_hex(8)
        user = run + "@example.invalid"
        fixture = HERE / "fixture.py"
        if not fixture.is_file() and not args.dry_run:
            raise FileNotFoundError("fixture.py not yet available")
        objects = resources(run, fixture.read_text() if fixture.is_file() else "# pending fixture\n")
        target = {"run": run, "context": args.context, "clusterUID": cluster_uid,
                  "user": user, "anchor": str(anchor_path)}
        (out / "target.json").write_text(json.dumps(target, indent=2))
        if args.dry_run:
            for obj in objects:
                command(k + ["create", "--dry-run=server", "-f", "-"], json.dumps(obj))
                print("server dry-run:", obj["kind"], obj["metadata"]["name"])
            return 0
        api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}", "--gateway-url",
               f"http://127.0.0.1:{args.port}", "--user-id", user, "-n", "kagent", "-o", "json"]
        check_tools()
        journal = Journal(out / "journal.json")
        journal.write({"target": target, "objects": [], "sessions": [], "pending": None})
        records = []
        forward = None
        failure = None
        try:
            for obj in objects:
                journal.intent("object", {"kind": obj["kind"], "name": obj["metadata"]["name"]})
                result = json.loads(command(k + ["create", "-f", "-", "-o", "json"], json.dumps(obj)))
                journal.confirm({"kind": obj["kind"], "name": result["metadata"]["name"],
                                 "uid": result["metadata"]["uid"]})
            command(k + ["rollout", "status", f"deployment/{run}-fixture", "--timeout=180s"], timeout=210)
            for suffix in ("parent", "remote"):
                command(k + ["wait", "--for=condition=Ready", f"agent/{run}-{suffix}", "--timeout=300s"], timeout=330)
            log = (out / "forward.log").open("w")
            forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
                "service/kagent-controller", f"{args.port}:8083"], stdout=log, stderr=subprocess.STDOUT)
            for _ in range(30):
                if forward.poll() is not None:
                    raise RuntimeError("port-forward exited")
                if f"Forwarding from 127.0.0.1:{args.port}" in (out / "forward.log").read_text():
                    break
                time.sleep(1)
            else:
                raise TimeoutError("port-forward not ready")
            for suffix in ("parent", "remote"):
                agent = f"{run}-{suffix}"
                journal.intent("session", {"name": agent})
                data = json.loads(command(api + ["agent", "session", "create", "--agent", agent,
                                                  "--request-id", agent]))
                session = data["session"]
                if (session["agent"]["ref"] != {"name": agent, "namespace": "kagent"}
                        or not re.fullmatch(r"[0-9a-fA-F-]{36}", session["id"])):
                    raise ValueError("session identity mismatch")
                journal.confirm({"name": agent, "id": session["id"], "agent": session["agent"]})
                (out / f"{suffix}-session.json").write_text(json.dumps(data, indent=2))
                message = {"messageId": str(uuid.uuid4()), "contextId": session["id"],
                           "role": "ROLE_USER", "parts": [{"text": "Review release 42."}]}
                result = rpc(args.port, agent, user, "SendMessage",
                             {"message": message, "configuration": {"blocking": True}})
                (out / f"{suffix}-send.json").write_text(json.dumps(result, indent=2))
                (out / f"{suffix}-fixture.log").write_text(command(k + ["logs", f"deployment/{run}-fixture"]))
                task = validate_task(result.get("task"), session["id"])
                current = validate_task(rpc(args.port, agent, user, "GetTask", {"id": task["id"]}), session["id"])
                if current["id"] != task["id"]:
                    raise ValueError("GetTask task mismatch")
                (out / f"{suffix}-task.json").write_text(json.dumps(current, indent=2))
                record = validate_current(current, session["id"], task["id"], suffix)
                records.append(record)
                (out / f"{suffix}-actors.txt").write_text(command([
                    "kubectl-ate", "--kubeconfig", str(private), "--context", args.context,
                    "get", "actors", "-A"]))
                (out / f"{suffix}-fixture.log").write_text(command(k + ["logs", f"deployment/{run}-fixture"]))
                validate_stage_observations((out / f"{suffix}-fixture.log").read_text(), suffix, records)
                print(suffix, "session", session["id"], "task", task["id"], current["status"]["state"])
                if suffix == "parent":
                    print("verified transfer to reviewer")
                print("verified lookup:", json.dumps(record, sort_keys=True))
            print("Tool observations verified: parent and remote, release 42.")
        except (Exception, KeyboardInterrupt) as exc:
            failure = exc
            (out / "failure.txt").write_text(f"{type(exc).__name__}: {exc}\n")
        finally:
            errors = []
            try:
                if journal.read()["sessions"] and (forward is None or forward.poll() is not None):
                    raise RuntimeError("owned port-forward unavailable; use CLI recovery")
                from recover import cleanup, Backend
                cleanup(journal, Backend(base, api, out, target))
            except Exception as exc:
                errors.append("cleanup: " + str(exc))
            if forward:
                forward.terminate()
                try:
                    forward.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    forward.kill()
                    forward.wait(timeout=10)
                log.close()
            (out / "cleanup.txt").write_text("\n".join(errors) + "\n" if errors else
                                             "Sessions absent and owned objects removed by UID.\n")
            if errors:
                print("CLEANUP INCOMPLETE:", "; ".join(errors), file=sys.stderr)
                return 1
        if failure:
            print("RUN FAILED:", type(failure).__name__, str(failure), file=sys.stderr)
            return 1
        print("Sessions absent and owned objects removed by UID.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
