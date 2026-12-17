"""Correlate a current M14 task with its fixture's cumulative raw log."""

import json
import re


def validate_turn(task, logs, operation, action, value):
    if (not isinstance(operation, str) or not re.fullmatch(r"[0-9a-f]{32}", operation)
            or value not in ("baseline", "source", "fork")
            or action not in ("READ", "WRITE baseline", "WRITE source", "WRITE fork")
            or (action.startswith("WRITE ") and action != "WRITE " + value)):
        raise ValueError("invalid operation, action or value")
    verb = action.split()[0]
    path = "/data/workspace/m14-marker"
    text = f"M14 {operation} {value}"
    if verb == "WRITE":
        command = f"printf '%s' '{value}' > {path} && printf '{text}'"
    else:
        command = (f"v=$(cat {path}) || exit 1; "
                   f"case \"$v\" in baseline|source|fork) printf 'M14 {operation} %s' \"$v\";; "
                   "*) exit 1;; esac")
    if not isinstance(task, dict) or not isinstance(task.get("artifacts"), list):
        raise ValueError("missing task artifacts")
    calls, responses, texts = [], [], []
    for artifact in task["artifacts"]:
        if not isinstance(artifact, dict) or not isinstance(artifact.get("parts"), list):
            raise ValueError("invalid artifact")
        for part in artifact["parts"]:
            if not isinstance(part, dict) or ("text" in part and "data" in part):
                raise ValueError("invalid or mixed task part")
            if "text" in part:
                texts.append(part["text"])
            if "data" in part:
                metadata = part.get("metadata")
                if not isinstance(metadata, dict) or not isinstance(part["data"], dict):
                    raise ValueError("invalid typed task part")
                kind = metadata.get("kagent.dev/a2a/part-type")
                if kind == "function_call":
                    calls.append(part["data"])
                elif kind == "function_response":
                    responses.append(part["data"])
    ident = "m14_" + operation
    if (texts != [text]
            or calls != [{"args": {"command": command}, "id": ident, "name": "Bash"}]
            or responses != [{"id": ident, "name": "Bash", "response": {"result": text}}]):
        raise ValueError("current task call, response or text mismatch")
    if not isinstance(logs, str):
        raise ValueError("fixture log must be text")
    uses, results = [], []
    for line in logs.splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or item.get("operation") != operation:
            continue
        if item.get("event") == "tool_use":
            uses.append(item)
        elif item.get("event") == "tool_result":
            results.append(item)
    if (len(uses) != 1 or uses[0].get("action") != verb
            or len(results) != 1 or results[0].get("success") is not True
            or results[0].get("action") != verb or results[0].get("value") != value):
        raise ValueError("fixture use or result mismatch")
    return {"event": "tool_result", "operation": operation, "success": True,
            "action": verb, "value": value}
