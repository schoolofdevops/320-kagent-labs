#!/usr/bin/env python3
"""Isolated M12 managed ask-user attempt; always remove owned resources."""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from managed import completed, definitive_not_found, delete_options, paused, resources, send_request, verify_events
from ci import Client, LostReply
from scope import gate

HERE = Path(__file__).resolve().parent
PORT = 18093
KINDS = {"ConfigMap": ("/api/v1", "configmaps"), "Secret": ("/api/v1", "secrets"),
         "Service": ("/api/v1", "services"), "Deployment": ("/apis/apps/v1", "deployments"),
         "ModelConfig": ("/apis/api.kagent.dev/v1alpha3", "modelconfigs"),
         "Agent": ("/apis/api.kagent.dev/v1alpha3", "agents")}


def command(args, data=None, timeout=120):
    return subprocess.run(args, input=data, text=True, capture_output=True,
                          check=True, timeout=timeout).stdout


def verify_cluster_uid(caller, actual):
    query = ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]
    first, second = command(caller + query), command(actual + query)
    if not first or first != second:
        raise ValueError("cluster UID mismatch")
    return first


def session_id(data, name):
    session = data["session"]
    if (session["agent"]["ref"] != {"name": name, "namespace": "kagent"}
            or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", session["id"])):
        raise ValueError("session identity mismatch")
    return session["id"]


def raw_delete(base, path, options):
    return command(base + ["delete", "--raw", path, "-f", "-"], json.dumps(options))


def stop_forward(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig", metavar="KUBECONFIG")
    parser.add_argument("context", metavar="CONTEXT")
    parser.add_argument("evidence", metavar="EVIDENCE")
    parser.add_argument("--lost-reply", action="store_true")
    parser.add_argument("--port", type=int, default=PORT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--simulate-forward-loss", action="store_true")
    modes.add_argument("--simulate-partial-cleanup", action="store_true")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("port must be non-privileged")
    if not re.fullmatch(r"kind-[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?", args.context):
        parser.error("CONTEXT must be an explicit kind-NAME")
    config = str(Path(args.kubeconfig).resolve(strict=True))
    out = Path(args.evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid() or any(out.iterdir()):
        raise ValueError("evidence directory must be empty and owned by this user")
    os.chmod(out, 0o700)
    cluster = args.context.removeprefix("kind-")
    if cluster not in command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("explicit isolated cluster not found")
    caller = ["kubectl", "--kubeconfig", config, "--context", args.context]
    with tempfile.TemporaryDirectory(prefix="m12-kind-config-") as temp:
        private = Path(temp) / "config"
        private.write_text(command(["kind", "get", "kubeconfig", "--name", cluster]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", args.context]
        query = ["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]
        if command(caller + query) != command(base + query):
            raise ValueError("kubeconfig server mismatch")
        uid = verify_cluster_uid(caller, base)
        k = base + ["-n", "kagent"]
        name = "m12-" + secrets.token_hex(8)
        user = name + "@example.invalid"
        target = {"context": args.context, "clusterUID": uid, "run": name, "user": user}
        (out / "target.json").write_text(json.dumps(target, indent=2) + "\n")
        api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}", "--gateway-url",
               f"http://127.0.0.1:{args.port}", "--user-id", user, "-n", "kagent", "-o", "json"]
        created = []
        session = None
        forward = None
        failure = None
        unknown = False
        session_requested = False
        try:
            for obj in resources(name, (HERE / "fixture.py").read_text()):
                unknown = True
                response = json.loads(command(k + ["create", "-f", "-", "-o", "json"], json.dumps(obj)))
                created.append((obj["kind"], response["metadata"]["uid"]))
                (out / "owned.json").write_text(json.dumps(created) + "\n")
                unknown = False
            command(k + ["rollout", "status", f"deployment/{name}", "--timeout=180s"], timeout=210)
            command(k + ["wait", "--for=condition=Ready", f"agent/{name}", "--timeout=300s"], timeout=330)
            forward_log = (out / "forward.log").open("w")
            forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
                                           "service/kagent-controller", f"{args.port}:8083"],
                                       stdout=forward_log, stderr=subprocess.STDOUT)
            for _ in range(30):
                if forward.poll() is not None:
                    raise RuntimeError("port-forward exited")
                if f"Forwarding from 127.0.0.1:{args.port}" in (out / "forward.log").read_text():
                    break
                time.sleep(1)
            else:
                raise TimeoutError("port-forward not ready")
            session_requested = True
            session_data = json.loads(command(api + ["agent", "session", "create", "--agent", name,
                                                      "--request-id", name]))
            session = session_id(session_data, name)
            (out / "session.json").write_text(json.dumps(session_data, indent=2) + "\n")
            with gate(f"http://127.0.0.1:{args.port}", name, user, session) as scope:
                client = Client(name, user, session, out / "receipt.json",
                                base_url=scope.url, timeout=300)
                denied = urllib.request.Request(
                    scope.url + "/agents/kagent/" + name,
                    data=json.dumps(send_request(session, str(uuid.uuid4()))).encode(),
                    headers={"Content-Type": "application/json", "X-User-Id": "other@example.invalid"})
                try:
                    urllib.request.urlopen(denied, timeout=10).close()
                    raise ValueError("scope gate accepted wrong user")
                except urllib.error.HTTPError as exc:
                    if exc.code != 403:
                        raise
                task = client.start("Review release 42. The release environment is missing.")
                (out / "response.json").write_text(json.dumps(task, indent=2) + "\n")
                summary = paused(task, session)
                (out / "paused.json").write_text(json.dumps(summary, indent=2) + "\n")
                print("current state: TASK_STATE_INPUT_REQUIRED")
                print(json.dumps(summary, indent=2))
                answer = input("Type staging to continue this task: ").strip()
                if answer != "staging":
                    raise ValueError("continuation cancelled; expected staging")
                if args.lost_reply:
                    try:
                        client.continue_task(answer=[answer], simulate_lost_reply=True)
                        raise ValueError("lost reply simulation did not run")
                    except LostReply:
                        print("Continuation reply discarded; fetching without resending.")
                    code = ("import json,sys; sys.path.insert(0,sys.argv[6]); from ci import Client; "
                            "print(json.dumps(Client(sys.argv[1],sys.argv[2],sys.argv[3],"
                            "sys.argv[4],base_url=sys.argv[5],timeout=300).get_task()))")
                    result = command([sys.executable, "-c", code, name, user, session,
                                      str(out / "receipt.json"), scope.url, str(HERE)], timeout=330)
                    current = json.loads(result)
                else:
                    continued = client.continue_task(answer=[answer])
                    (out / "continued.json").write_text(json.dumps(continued, indent=2) + "\n")
                    completed(continued, summary["task_id"], session)
                    print("continuation:", continued["status"]["state"])
                    current = client.get_task()
                (out / "get-task.json").write_text(json.dumps(current, indent=2) + "\n")
                completed(current, summary["task_id"], session)
                verify_events(scope.events)
                expected = [{"task_id": summary["task_id"], "context_id": session,
                             "question_id": summary["question_id"],
                             "answers": [{"answer": ["staging"]}], "type": "ask_user_response"}]
                if scope.continuations != expected:
                    raise ValueError("outgoing continuation did not match paused question")
                (out / "continuation-request.json").write_text(json.dumps(scope.continuations[0], indent=2) + "\n")
                (out / "scope-events.json").write_text(json.dumps(scope.events, indent=2) + "\n")
                print("synthetic scope gate: wrong user HTTP 403")
                print("independent GetTask:", current["status"]["state"])
                print("scope events:", json.dumps(scope.events))
            if args.simulate_forward_loss:
                stop_forward(forward)
                print("Stopped only this run's port-forward after GetTask.")
        except (Exception, KeyboardInterrupt) as exc:
            failure = exc
            (out / "failure.txt").write_text(f"{type(exc).__name__}: {exc}\n")
        finally:
            errors = []
            if unknown or (session_requested and session is None):
                errors.append("creation outcome unknown; retain objects for investigation")
            if session:
                try:
                    current = json.loads(command(api + ["agent", "session", "get", session]))["session"]
                    if current["id"] != session or current["agent"] != session_data["session"]["agent"]:
                        raise ValueError("session identity mismatch")
                    deleted = json.loads(command(api + ["agent", "session", "delete", session, "--force"]))["session"]
                    if deleted["id"] != session or deleted["state"] != "RUNTIME_STATE_DELETED":
                        raise ValueError("session deletion not confirmed")
                    check = subprocess.run(api + ["agent", "session", "get", session],
                                           text=True, capture_output=True, timeout=60)
                    if not definitive_not_found(check.returncode, check.stderr):
                        raise ValueError("session absence not confirmed")
                    (out / "session-deleted.json").write_text(json.dumps(deleted, indent=2) + "\n")
                except Exception as exc:
                    errors.append("session cleanup: " + type(exc).__name__)
            if not errors:
                for kind, object_uid in reversed(created):
                    try:
                        current = json.loads(command(k + ["get", kind.lower(), name, "-o", "json"]))
                        options = delete_options(current, name, object_uid)
                        prefix, plural = KINDS[kind]
                        raw_delete(base, f"{prefix}/namespaces/kagent/{plural}/{name}", options)
                        command(k + ["wait", "--for=delete", f"{kind.lower()}/{name}", "--timeout=90s"], timeout=120)
                        if kind == "Agent" and args.simulate_partial_cleanup:
                            errors.append("simulated interruption after Agent deletion")
                            break
                    except Exception as exc:
                        errors.append(kind + ": " + type(exc).__name__)
                        if kind == "Agent":
                            break
            if forward:
                stop_forward(forward)
                forward_log.close()
            (out / "cleanup.txt").write_text("\n".join(errors) + "\n" if errors else
                                              "Session absent and owned objects removed by UID.\n")
            if errors:
                print("CLEANUP INCOMPLETE: " + "; ".join(errors), file=sys.stderr)
                return 1
        if failure:
            print(f"RUN FAILED: {type(failure).__name__}; see sanitized evidence directory", file=sys.stderr)
            return 1
        print("Session absent and owned objects removed by UID.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
