"""Optional isolated M12 waiting-task checkpoint experiment for M14.

The managed runtime and checkpoint boundary own cleanup. An uncertain create
retains the checkpoint guard and requires investigation before Session cleanup.
"""

import importlib.util
import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path


def factory(name):
    """Reuse the M12 fixture while applying the M14 runtime ownership label."""
    if not re.fullmatch(r"m14-[0-9a-f]{16}", name):
        raise ValueError("invalid M14 run name")
    root = Path(__file__).resolve().parent.parent / "m12"
    spec = importlib.util.spec_from_file_location("m12_managed_waiting", root / "managed.py")
    managed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(managed)
    objects = managed.resources(name, (root / "fixture.py").read_text())
    for obj in objects:
        obj["metadata"]["labels"] = {"m14-run": name}
        if obj["kind"] == "Service":
            obj["spec"]["selector"] = {"m14-run": name}
        elif obj["kind"] == "Deployment":
            obj["spec"]["selector"]["matchLabels"] = {"m14-run": name}
            obj["spec"]["template"]["metadata"]["labels"] = {"m14-run": name}
    return objects


def probe_waiting(control, session, task, request_id, mark_pending, rejected, record_success=None):
    """Record an attempted create before calling it; clear only on proven rejection."""
    mark_pending(True)
    try:
        checkpoint = control.create_checkpoint(session, task, request_id)
    except Exception as exc:
        if rejected(exc) is not True:
            raise
        reason = getattr(exc, "reason", None)
        if control.list_checkpoints(session) != []:
            raise ValueError("checkpoint list is not empty") from exc
        mark_pending(False)
        return {"rejected": True, "reason": reason, "checkpoint_count": 0}
    if record_success is not None:
        record_success(checkpoint)
    raise RuntimeError("waiting checkpoint unexpectedly created; retain for investigation")


def waiting_probe(control, session, task, marker, rejected):
    """Persist ownership intent before creating; leave the marker on uncertainty."""
    marker = Path(marker)
    request_id = str(uuid.uuid4())
    record = {"phase": "waiting-create-requested", "session_id": session,
              "head_task_id": task, "request_id": request_id}

    def save(exclusive=False):
        with marker.open("x" if exclusive else "w") as stream:
            os.chmod(marker, 0o600)
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())

    def pending(active):
        if active:
            save(exclusive=True)
        else:
            marker.unlink()

    def record_success(checkpoint):
        record["phase"] = "waiting-create-returned"
        record["checkpoint"] = checkpoint
        save()

    return probe_waiting(control, session, task, request_id, pending, rejected, record_success)


def _m12_module(name):
    path = Path(__file__).resolve().parent.parent / "m12" / (name + ".py")
    spec = importlib.util.spec_from_file_location("m14_waiting_m12_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(kubeconfig, context, anchor, evidence, port=18107, *, runtime_factory=None,
        checkpoint_factory=None, control_factory=None, task_client_factory=None,
        rejection_type=None):
    """Execute the optional control using an isolated runtime and checkpoint boundary."""
    here = Path(__file__).resolve().parent
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    if runtime_factory is None:
        from workload.runtime import runtime as runtime_factory
    if checkpoint_factory is None:
        from boundary import checkpoint as checkpoint_factory
    if control_factory is None or rejection_type is None:
        from control import Client, ControlError
        control_factory = control_factory or Client
        rejection_type = rejection_type or ControlError
    managed = _m12_module("managed")
    task_client_factory = task_client_factory or _m12_module("ci").Client
    out = Path(evidence)
    with runtime_factory(kubeconfig, context, anchor, evidence, port, resource_factory=factory) as rt:
        session = rt.create_session()
        client = task_client_factory(rt.agent, rt.user, session, out / "receipt.json",
                                     base_url=f"http://127.0.0.1:{rt.port}", timeout=300)
        task = client.start("Review release 42. The release environment is missing.")
        summary = managed.paused(task, session)
        with (out / "paused.json").open("x") as stream:
            json.dump(task, stream, indent=2)
            stream.write("\n")
        control = control_factory(rt.port, rt.user)

        def rejected(exc):
            reason = getattr(exc, "reason", None)
            return (isinstance(exc, rejection_type)
                    and isinstance(reason, str)
                    and "checkpoint requires a terminal task" in reason)

        probe = waiting_probe(control, session, summary["task_id"],
                              out / "checkpoint-active.json", rejected)
        continued = client.continue_task(answer=["staging"])
        managed.completed(continued, summary["task_id"], session)
        current = client.get_task()
        managed.completed(current, summary["task_id"], session)
        with checkpoint_factory(rt, session, summary["task_id"], evidence) as cp:
            result = {"session_id": session, "task_id": summary["task_id"],
                      "probe": probe, "continued": continued, "current": current,
                      "checkpoint": {"id": cp.id, "name": cp.name}}
            with (out / "waiting-result.json").open("x") as stream:
                json.dump(result, stream, indent=2)
                stream.write("\n")
    print(f"Input-required task: {task['id']} {task['status']['state']}")
    print(f"Checkpoint rejection: {probe['reason']}")
    print(f"Checkpoint list count: {probe['checkpoint_count']}")
    print(f"Independent GetTask: {current['id']} {current['status']['state']}")
    print(f"Checkpoint: {result['checkpoint']['name']} ({result['checkpoint']['id']})")
    print("Checkpoint and Session cleanup confirmed")
    return result


def main():
    parser = argparse.ArgumentParser(description="Optional M14 waiting-task checkpoint control")
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18107)
    args = parser.parse_args()
    run(args.kubeconfig, args.context, args.anchor, args.evidence, args.port)


if __name__ == "__main__":
    main()
