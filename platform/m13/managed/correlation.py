"""Correlate current typed task evidence with fixture receipts."""
import json
import re


def validate_current(task, context, task_id, stage):
    if (not isinstance(task, dict) or not task_id or task.get("id") != task_id
            or task.get("contextId") != context
            or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"
            or stage not in ("parent", "remote")):
        raise ValueError("task identity or current status mismatch")
    relevant = {}
    for artifact in task.get("artifacts", []):
        for part in artifact.get("parts", []):
            kind = part.get("metadata", {}).get("kagent.dev/a2a/part-type")
            data = part.get("data", {})
            if kind in ("function_call", "function_response") and data.get("name") in (
                    "lookup_release", "transfer_to_agent"):
                key = (data["name"], kind)
                if key in relevant:
                    raise ValueError("duplicate typed function evidence")
                relevant[key] = data
    names = ["lookup_release"]
    if stage == "parent":
        names.append("transfer_to_agent")
    expected_keys = {(name, kind) for name in names
                     for kind in ("function_call", "function_response")}
    if set(relevant) != expected_keys:
        raise ValueError("missing or unexpected typed function evidence")
    ids = set()
    for name in names:
        call = relevant[(name, "function_call")]
        result = relevant[(name, "function_response")]
        ident = call.get("id")
        if not isinstance(ident, str) or not ident or result.get("id") != ident or ident in ids:
            raise ValueError("call and result id mismatch")
        ids.add(ident)
    if stage == "parent" and relevant[("transfer_to_agent", "function_call")].get("args") != {"agent_name": "reviewer"}:
        raise ValueError("incorrect transfer")
    lookup = relevant[("lookup_release", "function_call")]
    response = relevant[("lookup_release", "function_response")].get("response", {})
    args = lookup.get("args", {})
    nonce = args.get("nonce")
    if (set(args) != {"release", "nonce"} or args["release"] != "42"
            or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce)):
        raise ValueError("unexpected lookup arguments")
    if stage == "parent":
        prefix = "Tool execution failed. Details: "
        if (set(response) != {"error", "isError"} or response["isError"] is not True
                or not isinstance(response["error"], str) or not response["error"].startswith(prefix)):
            raise ValueError("expected lookup denial")
        encoded = response["error"][len(prefix):]
    else:
        if set(response) != {"output"} or not isinstance(response["output"], str):
            raise ValueError("expected successful lookup")
        encoded = response["output"]
    try:
        record = json.loads(encoded)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid lookup record") from exc
    expected = {"principal": stage, "release": "42",
                "status": "denied" if stage == "parent" else "allowed", "nonce": nonce}
    if record != expected:
        raise ValueError("lookup record mismatch")
    return record


def validate_stage_observations(log, stage, records):
    stages = ["parent"] if stage == "parent" else ["parent", "remote"] if stage == "remote" else []
    if not stages or not isinstance(records, list) or len(records) != len(stages):
        raise ValueError("invalid observation stage")
    nonces = []
    for record, principal in zip(records, stages):
        if (not isinstance(record, dict) or set(record) != {"principal", "release", "status", "nonce"}
                or record["principal"] != principal or record["release"] != "42"
                or record["status"] != ("denied" if principal == "parent" else "allowed")
                or not isinstance(record["nonce"], str)
                or not re.fullmatch(r"[0-9a-f]{32}", record["nonce"])):
            raise ValueError("invalid verified receipt")
        nonces.append(record["nonce"])
    if len(set(nonces)) != len(nonces):
        raise ValueError("repeated nonce")
    try:
        receipts = [json.loads(line[len("tool receipt "):]) for line in log.splitlines()
                    if line.startswith("tool receipt ")]
    except ValueError as exc:
        raise ValueError("invalid tool receipt") from exc
    if receipts != records:
        raise ValueError("tool receipts do not match current tasks")
    return True
