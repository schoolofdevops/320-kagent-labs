#!/usr/bin/env python3
"""Verify saved M15 evidence offline."""

import argparse
import json
from pathlib import Path
import re


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    with path.open() as stream:
        return json.load(stream)


def records(path, strict=False):
    result = []
    for line in path.read_text().splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            require(not strict, f"{path.name}: malformed receipt line")
            continue
        if isinstance(item, dict):
            result.append(item)
        else:
            require(not strict, f"{path.name}: receipt is not an object")
    return result


def duration(record, start, end, label):
    a, b, elapsed = record.get(start), record.get(end), record.get("duration_ns")
    require(all(type(x) is int for x in (a, b, elapsed)) and a >= 0 and b >= a
            and elapsed == b - a, f"{label}: invalid duration")
    return elapsed


def verify(directory):
    directory = Path(directory)
    capture = read_json(directory / "capture.json")
    journal = read_json(directory / "journal.json")
    require(journal.get("objects") == [] and journal.get("sessions") == []
            and "pending" in journal and journal["pending"] is None, "journal not clean")
    agent = capture["agent"]
    require(isinstance(agent, str) and bool(agent), "missing agent")
    require(isinstance(journal.get("target"), dict) and journal["target"].get("run") == agent,
            "journal target.run missing or mismatched")
    optional = capture.get("optional")
    require(type(optional) is bool, "invalid optional flag")
    expected_modes = {"fail", "slow"} if optional else {"fast", "slow", "empty"}
    entries = capture["modes"]
    require(isinstance(entries, list) and len(entries) == len(expected_modes)
            and {e["mode"] for e in entries} == expected_modes, "mode set mismatch")
    fixtures, spans = records(directory / "fixture.log", strict=True), records(directory / "collector.log")
    seen_tasks, seen_sessions, seen_traces, seen_nonces = set(), set(), set(), set()
    results = {}
    for entry in entries:
        mode = entry["mode"]
        sid, taskid, trace = entry["session_id"], entry["task_id"], entry["trace_id"]
        for value, seen, label in ((sid, seen_sessions, "Session"), (taskid, seen_tasks, "task"),
                                   (trace, seen_traces, "trace")):
            require(isinstance(value, str) and bool(value) and value not in seen, f"{mode}: duplicate or missing {label}")
            seen.add(value)
        require(re.fullmatch(r"[0-9a-f]{32}", trace) is not None and int(trace, 16) != 0, f"{mode}: invalid trace")
        task = read_json(directory / f"{mode}-task.json")
        caller = read_json(directory / f"{mode}-caller.json")
        require(task.get("id") == taskid and task.get("contextId") == sid
                and task.get("status", {}).get("state") == "TASK_STATE_COMPLETED", f"{mode}: task mismatch")
        require(caller.get("trace_id") == trace and caller.get("name") == "m15 client send and retrieve"
                and caller.get("service") == "m15-lab-caller"
                and caller.get("attributes", {}).get("a2a.task.id") == taskid
                and caller["attributes"].get("gen_ai.conversation.id") == sid
                and re.fullmatch(r"[0-9a-f]{16}", str(caller.get("span_id", ""))),
                f"{mode}: caller mismatch")
        client_ns = duration(caller, "start_time_unix_nano", "end_time_unix_nano", mode + " caller")
        parts = [part for artifact in task["artifacts"] for part in artifact["parts"]]
        typed = lambda kind: [p["data"] for p in parts if isinstance(p, dict)
                              and p.get("metadata", {}).get("kagent.dev/a2a/part-type") == kind]
        calls, responses = typed("function_call"), typed("function_response")
        require(len(calls) == 1 and len(responses) == 1, f"{mode}: tool call/response not unique")
        call, response = calls[0], responses[0]
        args = call["args"]
        nonce = args.get("nonce")
        require(isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{32}", nonce)
                and nonce not in seen_nonces and args == {"release": "42", "nonce": nonce, "mode": mode},
                f"{mode}: invalid or repeated nonce/arguments")
        seen_nonces.add(nonce)
        callid = "call_m15_" + nonce
        require(call.get("id") == callid and call.get("name") == "lookup_release"
                and response.get("id") == callid and response.get("name") == "lookup_release",
                f"{mode}: tool identity mismatch")
        payload = response["response"]
        if mode == "fail":
            prefix = "Tool execution failed. Details: "
            require(payload.get("isError") is True and isinstance(payload.get("error"), str)
                    and payload["error"].startswith(prefix), f"{mode}: failure response missing")
            output = json.loads(payload["error"][len(prefix):])
        else:
            require(payload.get("isError", False) is False, f"{mode}: unexpected tool failure")
            output = json.loads(payload["output"])
        expected = {"release": "42", "nonce": nonce, "mode": mode,
                    "status": "failed" if mode == "fail" else "ok",
                    "result_count": None if mode == "fail" else 0 if mode == "empty" else 1}
        require(output == expected and type(output.get("result_count")) is type(expected["result_count"]),
                f"{mode}: tool response mismatch")
        matching = [r for r in fixtures if r.get("nonce") == nonce]
        require(len(matching) == 1, f"{mode}: fixture receipt missing or duplicated")
        receipt = matching[0]
        require(all(k in receipt and receipt[k] == v and type(receipt[k]) is type(v)
                    for k, v in expected.items()),
                f"{mode}: fixture receipt mismatch")
        fixture_ns = duration(receipt, "start_monotonic_ns", "end_monotonic_ns", mode + " fixture")
        parent = receipt.get("traceparent")
        require(isinstance(parent, str) and re.fullmatch(r"00-" + trace + r"-[0-9a-f]{16}-[0-9a-f]{2}", parent),
                f"{mode}: fixture trace mismatch")
        if mode == "slow":
            require(fixture_ns >= 600000000, "slow fixture duration below 600ms")
        matching_spans = [s for s in spans if s.get("trace_id") == trace
                          and s.get("attributes", {}).get("a2a.task.id") == taskid]
        tools = [s for s in matching_spans if s.get("name") == "execute_tool lookup_release"]
        requests = [s for s in matching_spans if s.get("name") == "a2a.request"]
        rejected = optional and mode == "slow"
        if rejected:
            require(not tools and any(
                s.get("event") == "export_rejected" and s.get("http_status") == 503
                and isinstance(s.get("spans"), list)
                and any(isinstance(item, dict) and item.get("trace_id") == trace
                        and item.get("task_id") == taskid
                        and item.get("name") == "execute_tool lookup_release"
                        and item.get("call_id") == callid
                        and isinstance(item.get("span_id"), str)
                        and re.fullmatch(r"[0-9a-f]{16}", item["span_id"])
                        and int(item["span_id"], 16) != 0
                        for item in s["spans"])
                for s in spans), f"{mode}: missing rejected export or unexpected tool span")
            results[mode] = (client_ns, fixture_ns, None, None, None)
            continue
        require(len(requests) == 1 and len(tools) == 1, f"{mode}: request/tool span missing or duplicate")
        request, tool = requests[0], tools[0]
        for span in (request, tool):
            require(span.get("service") == agent and span["attributes"].get("gen_ai.conversation.id") == sid,
                    f"{mode}: span service/Session mismatch")
            duration(span, "start_time_unix_nano", "end_time_unix_nano", mode + " span")
        require(request["attributes"].get("a2a.task.state") == "TASK_STATE_COMPLETED"
                and tool["attributes"].get("gen_ai.operation.name") == "execute_tool"
                and tool["attributes"].get("gen_ai.tool.name") == "lookup_release"
                and tool["attributes"].get("gen_ai.tool.call.id") == callid, f"{mode}: span attributes mismatch")
        flags = tool["content_present"]
        standard, legacy = flags.get("gen_ai.tool.call.result"), flags.get("gcp.vertex.agent.tool_response")
        require(type(standard) is bool and type(legacy) is bool, f"{mode}: missing payload presence flags")
        require(standard is False and legacy is True,
                f"{mode}: pinned payload flags changed (expected standard=false, legacy=true); inspect runtime telemetry")
        if mode == "slow":
            require(tool["duration_ns"] + 10000000 >= fixture_ns,
                    "slow tool span is more than 10ms shorter than fixture delay window")
        results[mode] = (client_ns, fixture_ns, tool["duration_ns"], standard, legacy)
    require(len(fixtures) == len(seen_nonces)
            and all(r.get("nonce") in seen_nonces for r in fixtures),
            "fixture log contains extra unmatched receipts")
    if not optional:
        require(results["slow"][2] > results["fast"][2], "slow tool span not longer than fast")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence")
    args = parser.parse_args()
    try:
        result = verify(args.evidence)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(1, f"Verification failed: {exc}\n")
    print("Mode  caller_ms  delay_window_ms  tool_ms  standard_result  legacy_response")
    for mode, (caller, fixture, tool, standard, legacy) in result.items():
        tool_text = f"{tool / 1e6:.2f}" if tool is not None else "rejected"
        print(f"{mode}  {caller / 1e6:.2f}  {fixture / 1e6:.2f}  {tool_text}  {standard}  {legacy}")
    print("Payload flags report presence only; absent telemetry does not mean an empty result.")


if __name__ == "__main__":
    main()
