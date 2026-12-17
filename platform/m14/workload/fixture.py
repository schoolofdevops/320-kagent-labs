"""Offline Anthropic Messages fixture for scoped M14 workspace operations."""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROMPT = re.compile(r"M14 ([0-9a-f]{32}) (?:WRITE (baseline|source|fork)|(READ))")
PATH = "/data/workspace/m14-marker"


def text_parts(content):
    if isinstance(content, str):
        return [content]
    if isinstance(content, list):
        return [p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"]
    return []


def json_keys(value):
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    allowed = {"result", "stdout", "stderr", "exit_code", "output", "type", "content"}
    return sorted(k for k in parsed if k in allowed)


def envelope_shape(value):
    allowed = {"stdout", "stderr", "exit", "code", "result", "output", "type",
               "content", "text", "true", "false", "success"}
    return re.sub(r"[a-zA-Z0-9_]+",
                  lambda match: match.group() if match.group().lower() in allowed else "*",
                  value[:500])


def known_tags(value):
    allowed = {"system-reminder", "local-command-stdout", "tool-use", "status", "output", "result"}
    return [tag for tag in re.findall(r"<(/?[a-z][a-z-]*)>", value)
            if tag.lstrip("/") in allowed]


def response(payload):
    messages = payload.get("messages", [])
    # The last user text starts a new turn, even if it is malformed.
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        texts = text_parts(msg.get("content")) if msg.get("role") == "user" else []
        content = msg.get("content")
        has_results = (isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "tool_result" for part in content))
        if has_results:
            texts = [text for text in texts if not re.fullmatch(
                r"<system-reminder>\n<([a-z_-]+)>[^<>]*</\1>\n</system-reminder>\n?", text)]
        if texts:
            prompt = texts[-1]
            break
    else:
        return {"type": "text", "text": "Invalid M14 request"}
    match = PROMPT.fullmatch(prompt)
    if not match:
        shapes = []
        for message in messages[-8:]:
            texts = text_parts(message.get("content"))
            content = message.get("content")
            shapes.append({"role": message.get("role") if message.get("role") in ("user", "assistant") else "other",
                           "content_type": type(content).__name__,
                           "parts": [p.get("type") if p.get("type") in ("text", "tool_use", "tool_result") else "other"
                                     for p in content if isinstance(p, dict)] if isinstance(content, list) else [],
                           "text_shapes": [envelope_shape(text) for text in texts],
                           "text_shape": envelope_shape(texts[-1]) if texts else None})
        print(json.dumps({"event": "invalid_request", "messages": shapes}), file=sys.stderr, flush=True)
        return {"type": "text", "text": "Invalid M14 request"}
    operation, value, read = match.groups()
    ident = "m14_" + operation
    if read:
        command = (f"v=$(cat {PATH}) || exit 1; "
                   f"case \"$v\" in baseline|source|fork) printf 'M14 {operation} %s' \"$v\";; "
                   "*) exit 1;; esac")
    else:
        command = (f"printf '%s' '{value}' > {PATH} && "
                   f"printf 'M14 {operation} {value}'")
    expected = {"type": "tool_use", "id": ident, "name": "Bash",
                "input": {"command": command}}
    seen = False
    start = index + 1
    if has_results and index > 0 and messages[index - 1].get("role") == "assistant":
        start = index - 1
    for msg in messages[start:]:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if msg.get("role") == "assistant" and part == expected:
                seen = True
            elif (seen and msg.get("role") == "user" and part.get("type") == "tool_result"
                  and part.get("tool_use_id") == ident):
                result = part.get("content")
                original = result
                if isinstance(result, list):
                    result = "".join(text_parts(result))
                if isinstance(result, str):
                    wrapped = re.fullmatch(
                        rf"(M14 {operation} (?:baseline|source|fork))"
                        r"\n\n<system-reminder>\n<([a-z_-]+)>[^<>]*</\2>\n</system-reminder>",
                        result)
                    if wrapped:
                        result = wrapped.group(1)
                valid = (not part.get("is_error", False) and isinstance(result, str)
                         and re.fullmatch(rf"M14 {operation} (baseline|source|fork)", result)
                         and (read or result == f"M14 {operation} {value}"))
                if valid:
                    event = {"event": "tool_result", "operation": operation, "success": True,
                             "action": "READ" if read else "WRITE", "value": result.rsplit(" ", 1)[1]}
                else:
                    event = {"event": "tool_result", "operation": operation,
                                  "success": False, "result_type": type(original).__name__,
                                  "is_error": bool(part.get("is_error", False)),
                                  "length": len(result) if isinstance(result, str) else None,
                                  "exact_marker": bool(isinstance(result, str) and
                                      re.fullmatch(rf"M14 {operation} (baseline|source|fork)", result)),
                                  "contains_marker": bool(isinstance(result, str) and
                                      f"M14 {operation} " in result),
                                  "json_keys": json_keys(result),
                                  "shape": envelope_shape(result) if isinstance(result, str) else None,
                                  "tags": known_tags(result) if isinstance(result, str) else None,
                                  "list_types": [p.get("type") for p in original if isinstance(p, dict)]
                                      if isinstance(original, list) else None}
                print(json.dumps(event), file=sys.stderr, flush=True)
                return {"type": "text", "text": result if valid else "M14 tool result rejected"}
    if seen:
        return {"type": "text", "text": "M14 tool result missing"}
    print(json.dumps({"event": "tool_use", "operation": operation,
                      "action": "READ" if read else "WRITE"}), file=sys.stderr, flush=True)
    return expected


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path != "/ready":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/messages":
            self.send_error(404)
            return
        try:
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            block = response(payload)
        except (ValueError, TypeError, KeyError):
            self.send_error(400)
            return
        tool = block["type"] == "tool_use"
        reason = "tool_use" if tool else "end_turn"
        message = {"id": "msg_m14", "type": "message", "role": "assistant",
                   "model": payload.get("model", "fixture"), "content": [block],
                   "stop_reason": reason, "stop_sequence": None,
                   "usage": {"input_tokens": 1, "output_tokens": 1}}
        if payload.get("stream"):
            start = dict(message, content=[], stop_reason=None)
            events = [
                ("message_start", {"type": "message_start", "message": start}),
                ("content_block_start", {"type": "content_block_start", "index": 0,
                 "content_block": dict(block, input={}) if tool else {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                 "delta": {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
                 if tool else {"type": "text_delta", "text": block["text"]}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta", "delta": {
                    "stop_reason": reason, "stop_sequence": None}, "usage": {"output_tokens": 1}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n"
                           for name, data in events).encode()
            content_type = "text/event-stream"
        else:
            body = json.dumps(message).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
