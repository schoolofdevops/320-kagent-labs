#!/usr/bin/env python3
"""Run only against an explicitly selected disposable kind cluster."""
import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from managed import delete_options, extract, resources
from controls import denial_proved, recovery_proved, pod_identity, snapshot
from recover import validate_receipt

KINDS = {
    "ConfigMap": ("/api/v1", "configmaps"),
    "Secret": ("/api/v1", "secrets"),
    "Service": ("/api/v1", "services"),
    "Deployment": ("/apis/apps/v1", "deployments"),
    "ModelConfig": ("/apis/api.kagent.dev/v1alpha3", "modelconfigs"),
    "Agent": ("/apis/api.kagent.dev/v1alpha3", "agents"),
}


def run(args, data=None, timeout=60):
    return subprocess.run(args, input=data, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=timeout).stdout


def verify_cluster_uid(caller, kind):
    query = ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]
    first, second = run(caller + query), run(kind + query)
    if not first or first != second:
        raise RuntimeError("cluster UID mismatch")
    return second


def session_id(data, name):
    ref = data["session"]["agent"]["ref"]
    identifier = data["session"]["id"]
    if ref != {"name": name, "namespace": "kagent"} or not re.fullmatch(
            r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", identifier):
        raise ValueError("session identity could not be verified")
    return identifier


def capture_inventory_safely(out, k, config, context):
    errors = []
    try:
        (out / "pods.txt").write_text(run(k + ["get", "pods", "-o", "wide"]))
    except Exception:
        errors.append("Pod inventory unavailable or evidence write failed")
    try:
        if not capture_actor_inventory(out, config, context):
            errors.append("Actor inventory unavailable")
    except Exception:
        errors.append("Actor inventory evidence write failed")
    return errors


def safe_error(exc):
    """Report recognizable failure categories, never arbitrary stderr or argv."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return "command timed out; outcome may be unknown"
    stderr = getattr(exc, "stderr", "") or ""
    categories = ("timed out", "timeout", "connection refused", "forbidden",
                  "not found", "unauthorized", "deadline exceeded", "unable to connect",
                  "no matches for kind", "context deadline exceeded")
    found = [item for item in categories if item in stderr.lower()]
    return "command failed: " + (", ".join(found) if found else "details suppressed")


def capture_actor_inventory(out, config, context):
    try:
        result = run(["kubectl-ate", "--kubeconfig", config, "--context", context,
                      "get", "actors", "-A"])
        if not result.strip():
            raise ValueError("empty actor inventory")
        (out / "actors.txt").write_text(result)
        return True
    except Exception as exc:
        (out / "actors.txt.error").write_text(safe_error(exc) + "\n")
        return False


def capture_readiness(out, k, name):
    # Only selected status fields, never kubeconfig, Secret, Pod env or logs.
    for label, resource, expression in (
        ("agent", f"agent/{name}", "{range .status.conditions[*]}{.type}{' '}{.status}{' '}{.reason}{'\\n'}{end}"),
        ("deployment", f"deployment/{name}", "{range .status.conditions[*]}{.type}{' '}{.status}{' '}{.reason}{'\\n'}{end}"),
    ):
        try:
            text = run(k + ["get", resource, "-o", "jsonpath=" + expression])
            # Kubernetes condition type/status/reason are identifiers, not free-form messages.
            lines = [line for line in text.splitlines() if re.fullmatch(r"[A-Za-z0-9_. -]{1,200}", line)]
            (out / f"readiness-{label}.txt").write_text("\n".join(lines) + "\n")
        except Exception as exc:
            (out / f"readiness-{label}.txt.error").write_text(safe_error(exc) + "\n")


def raw_delete(base, path, options):
    return run(base + ["delete", "--raw", path, "-f", "-"], json.dumps(options))


def stop_forward(process):
    process.terminate()
    try:
        process.wait(timeout=10)
        return True
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return False


def simulate_forward_loss(process):
    if not stop_forward(process):
        raise RuntimeError("could not stop the owned port-forward")


def write_recovery_receipt(out, target, saved, agent_uid, absence_verified):
    if not absence_verified:
        raise ValueError("Session absence not confirmed")
    receipt = {"target": target, "session": saved, "state": "RUNTIME_STATE_DELETED"}
    validate_receipt(receipt, target, saved, target["clusterUID"], agent_uid)
    path = out / "recovery-receipt.json"
    path.write_text(json.dumps(receipt) + "\n")
    path.chmod(0o600)


def project_route(agent, config, service, task, session):
    name = agent["metadata"]["name"]
    spec = agent["spec"]
    config_name = spec["template"]["inline"]["modelConfig"]["name"]
    service_name = service["metadata"]["name"]
    url = config["spec"]["anthropic"]["baseUrl"]
    if (config_name != config["metadata"]["name"] or config_name != name
            or service_name != name or url != f"http://{service_name}.kagent.svc.cluster.local:8080"
            or not any(port["port"] == 8080 for port in service["spec"]["ports"])
            or spec["harnessRef"]["name"] != "claude-default"
            or config["spec"]["provider"] != "Anthropic"):
        raise ValueError("live route references do not match")
    result = extract(task, session)
    task_id = task["task"]["id"]
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", task_id):
        raise ValueError("invalid task id")
    return {"agent": name, "harness": spec["harnessRef"]["name"], "modelconfig": config_name,
            "service": service_name, "base_url": url, "task_id": task_id, "result": result}


def main():
    with tempfile.TemporaryDirectory(prefix="m10-kind-config-") as private:
        return main_with_config(Path(private))


def main_with_config(private):
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence", help="new empty private directory")
    parser.add_argument("--port", type=int, default=18090)
    parser.add_argument("--simulate-forward-loss", action="store_true",
                        help="validation only: stop this run's forward after the completed task")
    parser.add_argument("--simulate-partial-cleanup", action="store_true",
                        help="validation only: stop cleanup after removing the Agent")
    args = parser.parse_args()
    if not re.fullmatch(r"kind-[a-z0-9][a-z0-9.-]*", args.context) or not 1024 <= args.port <= 65535:
        parser.error("expected kind-NAME and a non-privileged port")
    out = Path(args.evidence).resolve()
    if not out.is_dir() or out.stat().st_uid != os.getuid() or any(out.iterdir()):
        parser.error("evidence must be an existing, empty directory owned by you")
    os.chmod(out, 0o700)
    config = str(Path(args.kubeconfig).resolve(strict=True))
    caller = ["kubectl", "--kubeconfig", config, "--context", args.context]
    cluster = args.context[5:]
    if cluster not in run(["kind", "get", "clusters"]).splitlines():
        raise RuntimeError("selected kind cluster not found")
    query = ["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"]
    server = run(caller + query)
    actual_config = run(["kind", "get", "kubeconfig", "--name", cluster])
    # Do not modify the caller's kubeconfig.
    temporary = private / "kubeconfig"
    temporary.write_text(actual_config)
    temporary.chmod(0o600)
    base = ["kubectl", "--kubeconfig", str(temporary), "--context", args.context]
    k = base + ["-n", "kagent"]
    actual = run(base + query)
    if not server or server != actual:
        raise RuntimeError("kubeconfig server does not match the selected kind cluster")
    uid = verify_cluster_uid(caller, base)
    name = "m10-" + secrets.token_hex(8)
    target = {"context": args.context, "server": server, "clusterUID": uid, "run": name}
    (out / "target.json").write_text(json.dumps(target) + "\n")
    api = ["kagent", "--api-url", f"http://127.0.0.1:{args.port}",
           "--gateway-url", f"http://127.0.0.1:{args.port}", "-n", "kagent", "-o", "json"]
    created = []
    forward = None
    session = None
    session_requested = False
    unknown_create = False
    failure = None
    evidence_errors = []
    try:
        run(k + ["get", "harness", "claude-default"])
        manifests = resources(name, "python:3.12.10-alpine", (HERE / "gateway.py").read_text())
        for obj in manifests:
            kind = obj["kind"]
            # create, never apply: pre-existing names must not be modified.
            unknown_create = True
            response = json.loads(run(k + ["create", "-f", "-", "-o", "json"], json.dumps(obj)))
            created.append((kind, response["metadata"]["uid"]))
            unknown_create = False
            (out / "owned.json").write_text(json.dumps(created) + "\n")
        try:
            run(k + ["rollout", "status", f"deployment/{name}", "--timeout=180s"], timeout=210)
            run(k + ["wait", "--for=condition=Ready", f"agent/{name}", "--timeout=240s"], timeout=270)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            (out / "readiness-error.txt").write_text(safe_error(exc) + "\n")
            capture_readiness(out, k, name)
            raise
        (out / "agent.json").write_text(run(k + ["get", "agent", name, "-o", "json"]))
        identity = pod_identity(json.loads(run(k + ["get", "pods", "-l", "m10-run=" + name, "-o", "json"])))
        _, before_invoke = snapshot(run, k, name, identity)
        log = (out / "forward.log").open("w")
        forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
                                         "service/kagent-controller", f"{args.port}:8083"],
                                   stdout=log, stderr=subprocess.STDOUT)
        for _ in range(30):
            if forward.poll() is not None:
                raise RuntimeError("controller port-forward failed")
            if "Forwarding from 127.0.0.1:" in (out / "forward.log").read_text():
                break
            time.sleep(1)
        else:
            raise RuntimeError("controller port-forward timed out")
        session_requested = True
        session_data = json.loads(run(api + ["agent", "session", "create", "--agent", name,
                                             "--request-id", name]))
        session = session_id(session_data, name)
        (out / "session.json").write_text(json.dumps(session_data) + "\n")
        task = run(api + ["agent", "invoke", "--session", session, "--task",
                          "Return the synthetic response."], timeout=300)
        (out / "invoke.json").write_text(task)
        result = extract(json.loads(task), session)
        (out / "managed.txt").write_text(result + "\n")
        agent = json.loads(run(k + ["get", "agent", name, "-o", "json"]))
        model = json.loads(run(k + ["get", "modelconfig", name, "-o", "json"]))
        service = json.loads(run(k + ["get", "service", name, "-o", "json"]))
        route = project_route(agent, model, service, json.loads(task), session)
        (out / "route.json").write_text(json.dumps(route, indent=2) + "\n")
        logs, events = snapshot(run, k, name, identity)
        (out / "managed-fixture.log").write_text(logs)
        if not recovery_proved(before_invoke, events):
            raise RuntimeError("managed credential injection not observed")
        print("Managed task completed; receiver credential_valid=true")
        # These direct controls run in the owned fixture Pod. No credential is printed.
        probe = (
            "import http.client,sys;"
            "c=http.client.HTTPConnection('127.0.0.1',int(sys.argv[1]),timeout=5);"
            "c.request('POST',sys.argv[2],b'{}',{'x-api-key':sys.argv[3]});"
            "r=c.getresponse();r.read();print(r.status)"
        )
        captures = {}
        def control(label, port, path, key, expected):
            snapshot(run, k, name, identity)
            value = run(k + ["exec", f"pod/{identity[0]}", "-c", "fixture", "--", "python3", "-c",
                             probe, str(port), path, key]).strip()
            if value != str(expected):
                raise ValueError(f"{label} returned unexpected status")
            log, captures[label] = snapshot(run, k, name, identity)
            (out / (label + ".log")).write_text(log)
            print(f"{label}: HTTP {value}")
        control("direct-denied-receiver", 8082, "/v1/messages", "m10-synthetic-key", 200)
        control("receiver-reject", 8080, "/v1/messages", "m10-invalid-key", 401)
        control("gateway-deny", 8080, "/denied/v1/messages", "m10-synthetic-key", 403)
        control("gateway-recover", 8080, "/v1/messages", "m10-synthetic-key", 200)
        reject = captures["receiver-reject"]
        before, after = reject, captures["gateway-deny"]
        if {"source": "receiver-allowed", "path": "/v1/messages",
            "credential_valid": False} not in reject[len(captures["direct-denied-receiver"]):]:
            raise ValueError("receiver rejection evidence missing")
        if not denial_proved(before, after):
            raise ValueError("gateway refusal evidence incomplete")
        if not recovery_proved(after, captures["gateway-recover"]):
            raise ValueError("gateway recovery evidence incomplete")
        print("Gateway refusal recorded; denied receiver count unchanged")
        if args.simulate_forward_loss:
            simulate_forward_loss(forward)
            print("Stopped this run's port-forward after the completed task")
    except (Exception, KeyboardInterrupt) as exc:
        failure = exc
    finally:
        cleanup_errors = []
        if created:
            evidence_errors.extend(capture_inventory_safely(out, k, str(temporary), args.context))
        if session_requested and session is None:
            cleanup_errors.append("Session creation outcome unknown; retain objects and investigate request-id " + name)
        if unknown_create:
            cleanup_errors.append("Object creation outcome unknown; inspect run label before manual recovery")
        if session:
            try:
                deleted = json.loads(run(api + ["agent", "session", "delete", session]))
                if deleted["session"]["id"] != session or deleted["session"]["state"] != "RUNTIME_STATE_DELETED":
                    raise ValueError("unexpected session deletion response")
                try:
                    (out / "session-deleted.json").write_text(json.dumps(deleted) + "\n")
                except OSError:
                    evidence_errors.append("Session deletion evidence write failed")
                check = subprocess.run(api + ["agent", "session", "get", session],
                                       text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
                if check.returncode == 0 or "code = NotFound" not in check.stderr:
                    raise ValueError("session absence not confirmed")
                write_recovery_receipt(out, target, session_data["session"], dict(created)["Agent"], True)
            except Exception as exc:
                cleanup_errors.append(f"session cleanup: {safe_error(exc)}")
        if not cleanup_errors:
            for kind, object_uid in reversed(created):
                try:
                    current = json.loads(run(k + ["get", kind.lower(), name, "-o", "json"]))
                    options = delete_options(current, name, object_uid)
                    prefix, plural = KINDS[kind]
                    path = f"{prefix}/namespaces/kagent/{plural}/{name}"
                    raw_delete(base, path, options)
                    run(k + ["wait", "--for=delete", f"{kind.lower()}/{name}", "--timeout=90s"], timeout=120)
                    if kind == "Agent" and args.simulate_partial_cleanup:
                        cleanup_errors.append("simulated interruption after Agent deletion")
                        break
                except Exception as exc:
                    cleanup_errors.append(f"{kind} cleanup: {safe_error(exc)}")
                    if kind == "Agent":
                        break
        if forward:
            try:
                if not stop_forward(forward):
                    cleanup_errors.append("port-forward did not stop promptly")
            except OSError:
                cleanup_errors.append("port-forward termination failed")
            try:
                log.close()
            except OSError:
                evidence_errors.append("port-forward log close failed")
        try:
            (out / "cleanup.txt").write_text("\n".join(cleanup_errors + evidence_errors) + ("\n" if cleanup_errors or evidence_errors else "Owned objects and session deletion verified.\n"))
        except OSError:
            evidence_errors.append("Cleanup evidence write failed")
        if cleanup_errors:
            print("CLEANUP INCOMPLETE: " + "; ".join(cleanup_errors), file=sys.stderr)
            return 1
        if evidence_errors:
            print("EVIDENCE INCOMPLETE: " + "; ".join(evidence_errors), file=sys.stderr)
            return 1
    if failure:
        if isinstance(failure, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            print(f"RUN FAILED: {safe_error(failure)}", file=sys.stderr)
        else:
            print(f"RUN FAILED: {failure}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
