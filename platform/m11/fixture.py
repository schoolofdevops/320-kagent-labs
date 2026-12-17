"""Deterministic local Anthropic Messages endpoint; logs marker presence only."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MARKERS = {
    "skill_body": "SKILL-BODY-M11",
    "history": "HISTORY-M11",
    "current": "CURRENT-M11",
    "workspace": "WORKSPACE-M11",
}


def observe(payload):
    text = json.dumps(payload.get("messages", []))
    observed = {name: marker in text for name, marker in MARKERS.items()}
    ids = set()
    for message in payload.get("messages", []):
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list):
            continue
        for part in content:
            if (isinstance(part, dict) and part.get("type") == "tool_result"
                    and not part.get("is_error", False)
                    and part.get("tool_use_id") in ("skill_a", "skill_b", "read_workspace")):
                ids.add(part["tool_use_id"])
    observed["tool_results"] = sorted(ids)
    return observed


def response(payload):
    messages = payload.get("messages", [])
    if not messages:
        return {"type": "tool_use", "id": "skill_m11", "name": "Skill",
                "input": {"skill": "m11-review:review"}}
    start = None
    prompt = ""
    tail = []
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        content = message.get("content")
        if message.get("role") != "user":
            continue
        if isinstance(content, list):
            candidates = [(pos, part.get("text", "")) for pos, part in enumerate(content)
                          if isinstance(part, dict) and part.get("type") == "text"]
            candidates = [(pos, value) for pos, value in candidates
                          if value and not value.startswith(("Base directory for this skill:", "REPO-A-", "REPO-B-"))]
            if not candidates:
                continue
            pos, content_text = candidates[-1]
            tail = [{"role": "user", "content": content[pos + 1:]}]
            content = content_text
        if (isinstance(content, str) and content
                and not content.startswith(("Base directory for this skill:", "REPO-A-", "REPO-B-"))):
            start = index
            prompt = content
            break
    if start is None:
        return {"type": "text", "text": "Synthetic response"}
    turn = tail + messages[start + 1:]
    text = json.dumps(turn)
    if prompt.startswith(("REVIEW-A", "REVIEW-B")):
        letter = prompt[7].lower()
        skill, read = f"skill_{letter}", f"read_{letter}"
        results = {}
        uses = set()
        for message in turn:
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if message.get("role") == "assistant" and part.get("type") == "tool_use":
                    uses.add(part.get("id"))
                elif message.get("role") == "user" and part.get("type") == "tool_result":
                    results[part.get("tool_use_id")] = part
        if skill not in results:
            if skill not in uses:
                return {"type": "tool_use", "id": skill, "name": "Skill",
                        "input": {"skill": "m11-review:review"}}
        elif not results[skill].get("is_error", False):
            if read not in results and read not in uses:
                return {"type": "tool_use", "id": read, "name": "Read",
                        "input": {"file_path": f"/tmp/repos/{letter}/review.txt"}}
            result = results.get(read)
            if (letter == "b" and result and not result.get("is_error", False)
                    and "READ-FORBIDDEN" in json.dumps(result.get("content", ""))
                    and "read_forbidden" not in uses and "read_forbidden" not in results):
                return {"type": "tool_use", "id": "read_forbidden", "name": "Read",
                        "input": {"file_path": "/tmp/repos/forbidden/secret.txt"}}
        return {"type": "text", "text": "Synthetic response"}
    for marker, path, ident in (
        ("READ-REPO-A", "/tmp/repos/a/review.txt", "read_a"),
        ("READ-REPO-B", "/tmp/repos/b/review.txt", "read_b"),
        ("READ-WORKSPACE", "/tmp/workspace/marker.txt", "read_workspace"),
    ):
        seen = text
        if ident == "read_workspace":
            seen += json.dumps(messages[start].get("content", []))
        if marker in prompt and ident not in seen:
            return {"type": "tool_use", "id": ident, "name": "Read",
                    "input": {"file_path": path}}
    if "RUN-SKILL" in prompt and "skill_m11" not in text:
        return {"type": "tool_use", "id": "skill_m11", "name": "Skill",
                "input": {"skill": "m11-review:review"}}
    return {"type": "text", "text": "Synthetic response"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/messages":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.observations.append(observe(payload))
        block = response(payload)
        tool = block["type"] == "tool_use"
        events = [
            ("message_start", {"type": "message_start", "message": {
                "id": "msg_m11", "type": "message", "role": "assistant", "model": "fixture",
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                     "content_block": (dict(block, input={}) if tool else {"type": "text", "text": ""})}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": ({"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
                                               if tool else {"type": "text_delta", "text": block["text"]})}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {
                "stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 1}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n"
                       for name, data in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 18091), Handler)
    server.observations = []
    server.serve_forever()
