#!/usr/bin/env python3
"""Run the M14 checkpoint comparison with independent receiver evidence."""

import argparse
import json
from pathlib import Path
import secrets
from contextlib import contextmanager

from correlation import validate_turn
from external import Ledger
from workload.runtime import runtime


@contextmanager
def capture_fixture(rt, out):
    try:
        yield
    finally:
        with (out / "fixture.log").open("x") as stream:
            stream.write(rt.logs())


def run(kubeconfig, context, anchor, evidence, port=18106, *,
        runtime_factory=None, checkpoint_factory=None):
    if checkpoint_factory is None:
        from boundary import checkpoint
        checkpoint_factory = checkpoint
    runtime_factory = runtime_factory or runtime
    out = Path(evidence)
    records = []
    used = set()

    def fresh():
        ident = secrets.token_hex(16)
        if ident in used:
            raise ValueError("repeated operation identifier")
        used.add(ident)
        return ident

    with runtime_factory(kubeconfig, context, anchor, evidence, port) as rt, capture_fixture(rt, out):
        def turn(sid, action, expected):
            ident = fresh()
            prompt = f"M14 {ident} {action}"
            task = rt.send(sid, prompt)
            logs = rt.logs()
            with (out / f"turn-{ident}.json").open("x") as stream:
                json.dump({"session_id": sid, "prompt": prompt, "task": task,
                           "fixture_log": logs}, stream, indent=2, sort_keys=True)
                stream.write("\n")
            if (not isinstance(task, dict) or not task.get("id")
                    or task.get("contextId") != sid
                    or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"):
                raise ValueError("task identity or state mismatch")
            text = f"M14 {ident} {expected}"
            receipt = validate_turn(task, logs, ident, action, expected)
            record = {"session_id": sid, "prompt": prompt, "task": task, "receipt": receipt}
            records.append(record)
            print(f"{sid}: {text}")
            return task["id"]

        source = rt.create_session()
        head = turn(source, "WRITE baseline", "baseline")
        with checkpoint_factory(rt, source, head, evidence) as cp:
            ledger = Ledger(out / "external.sqlite")
            before = ledger.read()
            if before != {"latest": None, "update_count": 0}:
                raise ValueError("external receiver is not empty")
            operation = fresh()
            ledger.apply(operation)
            after = ledger.read()
            expected = {"latest": {"operation_id": operation, "release": "42"}, "update_count": 1}
            if after != expected:
                raise ValueError("external update not confirmed")
            fork = cp.fork()
            if not fork or fork == source:
                raise ValueError("fork identity mismatch")
            after_fork = ledger.read()
            if after_fork != expected:
                raise ValueError("external state changed after fork")
            turn(source, "READ", "baseline")
            turn(fork, "READ", "baseline")
            turn(source, "WRITE source", "source")
            turn(fork, "WRITE fork", "fork")
            turn(source, "READ", "source")
            turn(fork, "READ", "fork")
            final = ledger.read()
            if final != expected:
                raise ValueError("external state changed during branch comparison")
            result = {"source_session": source, "fork_session": fork,
                      "checkpoint": {"id": cp.id, "name": cp.name},
                      "external": {"operation_id": operation, "before": before,
                                   "after": after, "after_fork": after_fork, "final": final},
                      "turns": records}
            with (out / "run.json").open("x") as stream:
                json.dump(result, stream, indent=2, sort_keys=True)
                stream.write("\n")
            print(f"Checkpoint {cp.name} ({cp.id}); fork {fork}")
            print("External receiver: " + json.dumps(final, sort_keys=True))
            print("External approval was not replayed.")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("evidence")
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18106)
    args = parser.parse_args()
    run(args.kubeconfig, args.context, args.anchor, args.evidence, args.port)


if __name__ == "__main__":
    main()
