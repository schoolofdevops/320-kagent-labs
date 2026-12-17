"""Capture M15 caller timing, task results and independent fixture telemetry."""
import argparse
import json
import sys
import time
from pathlib import Path

import gateway
import runtime


def _owner(meta, kind, name, uid):
    return any(ref.get("controller") is True and ref.get("kind") == kind
               and ref.get("name") == name and ref.get("uid") == uid
               for ref in meta.get("ownerReferences", []))


def reject_exports(rt):
    """Set the fault only in the single Pod owned by this run's Deployment."""
    deployments = [obj for obj in rt.objects if obj["kind"] == "Deployment"]
    if len(deployments) != 1 or deployments[0]["name"] != rt.agent:
        raise ValueError("owned Deployment not unique")
    uid = deployments[0]["uid"]
    base = rt.base + ["-n", "kagent"]
    deployment = json.loads(runtime.command(base + ["get", "deployment", rt.agent, "-o", "json"]))
    runtime.delete_options(deployment, rt.agent, uid)
    pods = json.loads(runtime.command(base + ["get", "pods", "-l", "m15-run=" + rt.agent, "-o", "json"]))["items"]
    if len(pods) != 1:
        raise ValueError("owned Pod not unique")
    meta = pods[0]["metadata"]
    if (meta.get("namespace") != "kagent" or meta.get("labels", {}).get("m15-run") != rt.agent
            or not meta.get("name") or not meta.get("uid")):
        raise ValueError("Pod identity mismatch")
    refs = [ref for ref in meta.get("ownerReferences", [])
            if ref.get("controller") is True and ref.get("kind") == "ReplicaSet"]
    if len(refs) != 1 or not refs[0].get("name") or not refs[0].get("uid"):
        raise ValueError("Pod owner mismatch")
    rs = json.loads(runtime.command(base + ["get", "replicaset", refs[0]["name"], "-o", "json"]))
    rmeta = rs["metadata"]
    if (rmeta.get("name") != refs[0]["name"] or rmeta.get("uid") != refs[0]["uid"]
            or rmeta.get("namespace") != "kagent"
            or not _owner(rmeta, "Deployment", rt.agent, uid)):
        raise ValueError("ReplicaSet ownership mismatch")
    runtime.command(base + ["exec", meta["name"], "-c", "collector", "--",
                            "touch", "/tmp/m15-reject-exports"])


def _has_export(text, task_id, trace_id, rejected):
    found = set()
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(record, dict):
            continue
        if rejected:
            if (record.get("event") == "export_rejected"
                    and type(record.get("http_status")) is int and record["http_status"] == 503
                    and any(isinstance(span, dict) and span.get("task_id") == task_id
                            and span.get("trace_id") == trace_id
                            and span.get("name") == "execute_tool lookup_release"
                            and isinstance(span.get("call_id"), str) and bool(span["call_id"])
                            for span in record.get("spans", []))):
                return True
        elif (record.get("trace_id") == trace_id
              and record.get("attributes", {}).get("a2a.task.id") == task_id):
            found.add(record.get("name"))
    return not rejected and {"execute_tool lookup_release", "a2a.request"} <= found


def _wait_export(rt, task_id, trace_id, rejected, timeout):
    deadline = time.monotonic() + timeout
    while True:
        if _has_export(rt.logs("collector"), task_id, trace_id, rejected):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError("matching collector export evidence missing")
        time.sleep(min(1, remaining))


def capture(rt, evidence, optional=False, timeout=60):
    evidence = Path(evidence)
    entries = []
    try:
        for index, mode in enumerate(("fail", "slow") if optional else ("fast", "slow", "empty")):
            if optional and index == 1:
                reject_exports(rt)
            sid = rt.create_session()
            task, span = gateway.invoke(rt, sid, "Review release 42 mode=" + mode)
            (evidence / (mode + "-task.json")).write_text(json.dumps(task, indent=2) + "\n")
            (evidence / (mode + "-caller.json")).write_text(json.dumps(span, indent=2) + "\n")
            task_id, trace_id = task["id"], span["trace_id"]
            _wait_export(rt, task_id, trace_id, optional and index == 1, timeout)
            entries.append({"mode": mode, "session_id": sid, "task_id": task_id, "trace_id": trace_id})
            print(f"{mode}  task={task_id}  Session={sid}  client_duration_ns={span['duration_ns']}")
    finally:
        active_error = sys.exc_info()[0] is not None
        log_errors = []
        for container in ("collector", "fixture"):
            try:
                (evidence / (container + ".log")).write_text(rt.logs(container))
            except Exception:
                log_errors.append(container)
        if log_errors and not active_error:
            raise RuntimeError("could not retain logs: " + ", ".join(log_errors))
    (evidence / "capture.json").write_text(json.dumps(
        {"agent": rt.agent, "optional": optional, "modes": entries}, indent=2) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--optional", action="store_true")
    args = parser.parse_args(argv)
    with runtime.runtime(args.kubeconfig, args.context, args.anchor, args.evidence, args.port) as rt:
        capture(rt, Path(args.evidence), optional=args.optional)


if __name__ == "__main__":
    main()
