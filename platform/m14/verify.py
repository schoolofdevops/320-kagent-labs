#!/usr/bin/env python3
"""Verify saved M14 run evidence without contacting the runtime."""

import argparse
import json
import os
from pathlib import Path
import re
import uuid

from external import Ledger
from correlation import validate_turn


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def verify(evidence):
    directory = Path(evidence)
    with (directory / "run.json").open() as stream:
        data = json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("run evidence must be an object")
    source, fork = data["source_session"], data["fork_session"]
    if not nonempty(source) or not nonempty(fork) or source == fork:
        raise ValueError("invalid Session identities")
    checkpoint = data["checkpoint"]
    if not isinstance(checkpoint, dict) or not all(
            nonempty(checkpoint.get(key)) for key in ("id", "name")):
        raise ValueError("invalid checkpoint identity")
    turns = data["turns"]
    if not isinstance(turns, list) or len(turns) != 7:
        raise ValueError("expected seven turns")
    expected = [
        (source, "WRITE baseline", "baseline"),
        (source, "READ", "baseline"), (fork, "READ", "baseline"),
        (source, "WRITE source", "source"), (fork, "WRITE fork", "fork"),
        (source, "READ", "source"), (fork, "READ", "fork"),
    ]
    ids, nonces = set(), set()
    logs = (directory / "fixture.log").read_text()
    for record, (sid, action, value) in zip(turns, expected):
        if not isinstance(record, dict) or record.get("session_id") != sid:
            raise ValueError("turn Session mismatch")
        prompt = record.get("prompt")
        match = re.fullmatch(r"M14 ([0-9a-f]{32}) " + re.escape(action),
                             prompt) if isinstance(prompt, str) else None
        if not match or match[1] in nonces:
            raise ValueError("turn prompt or operation nonce mismatch")
        nonce = match[1]
        nonces.add(nonce)
        task = record["task"]
        if not isinstance(task, dict):
            raise ValueError("invalid task")
        task_id = task.get("id")
        if not nonempty(task_id) or task_id in ids or task.get("contextId") != sid:
            raise ValueError("task identity mismatch")
        ids.add(task_id)
        if task.get("status", {}).get("state") != "TASK_STATE_COMPLETED":
            raise ValueError("task not completed")
        receipt = validate_turn(task, logs, nonce, action, value)
        if record.get("receipt") != receipt or record["receipt"].get("success") is not True:
            raise ValueError("tool receipt mismatch")

    if os.path.lexists(directory / "checkpoint-active.json"):
        raise ValueError("checkpoint cleanup is still active")
    with (directory / "checkpoint.json").open() as stream:
        boundary = json.load(stream)
    if not isinstance(boundary, dict):
        raise ValueError("invalid checkpoint record")
    checkpoint_id = checkpoint["id"]
    if (str(uuid.UUID(checkpoint_id)) != checkpoint_id
            or boundary.get("checkpoint_id") != checkpoint_id
            or boundary.get("name") != checkpoint["name"]
            or boundary.get("session_id") != source
            or boundary.get("head_task_id") != turns[0]["task"]["id"]
            or boundary.get("phase") != "cleaned"):
        raise ValueError("checkpoint boundary mismatch")
    tag = boundary.get("tag")
    if (not isinstance(tag, dict) or tag.get("name") != "checkpoint-" + checkpoint_id
            or not nonempty(tag.get("uid")) or not nonempty(tag.get("atespace"))):
        raise ValueError("checkpoint Tag mismatch")
    forks = boundary.get("forks")
    if (not isinstance(forks, list) or len(forks) != 1
            or not isinstance(forks[0], dict) or forks[0].get("id") != fork
            or forks[0].get("phase") != "deleted"):
        raise ValueError("checkpoint fork mismatch")

    external = data["external"]
    operation = external["operation_id"]
    if (not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation)
            or operation in nonces):
        raise ValueError("external operation identity mismatch")
    before = {"latest": None, "update_count": 0}
    after = {"latest": {"operation_id": operation, "release": "42"}, "update_count": 1}
    for key, expected_state in (("before", before), ("after", after),
                                ("after_fork", after), ("final", after)):
        state = external[key]
        if (state != expected_state or not isinstance(state, dict)
                or type(state.get("update_count")) is not int):
            raise ValueError(f"external {key} mismatch")
    if Ledger.open_existing(directory / "external.sqlite").read() != after:
        raise ValueError("independent receiver state mismatch")
    return source, fork, operation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", help="directory containing run.json and external.sqlite")
    args = parser.parse_args()
    try:
        source, fork, operation = verify(args.evidence)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")
    print(f"Common value: baseline (source {source}, fork {fork})")
    print("Final values: source=source, fork=fork")
    print(f"External receiver: update count=1, operation ID={operation}")


if __name__ == "__main__":
    main()
