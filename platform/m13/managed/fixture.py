"""Isolated deterministic model and MCP fixture for the M13 delegation lab."""
import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def safe(value):
    return re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value))[:100]


def reply(request):
    messages = request.get("messages", [])
    answer = next((m.get("content") for m in reversed(messages)
                   if m.get("role") == "tool"), None)
    if answer is not None:
        if not isinstance(answer, str):
            answer = json.dumps(answer, sort_keys=True)
        message = {"role": "assistant", "content": "Received lookup record: " + answer}
        reason = "stop"
    else:
        offered = [t.get("function", {}) for t in request.get("tools", [])
                   if t.get("type") == "function"]
        print("model tools " + json.dumps([
            {"name": safe(t.get("name", "")),
             "required": [safe(k) for k in t.get("parameters", {}).get("required", [])]}
            for t in offered]), flush=True)
        selected = next((t for t in offered if t.get("name", "").endswith("reviewer")), None)
        if selected is None:
            selected = next((t for t in offered if t.get("name", "").endswith("lookup_release")), None)
        if selected is None:
            selected = next((t for t in offered if t.get("name") == "transfer_to_agent"), None)
        if selected is None:
            message = {"role": "assistant", "content": "No review tool was offered."}
            reason = "stop"
        else:
            name = selected["name"]
            required = selected.get("parameters", {}).get("required", [])
            args = {key: ("42" if key == "release" else "Review release 42")
                    for key in required}
            if name == "transfer_to_agent":
                args = {"agent_name": "reviewer"}
            elif name.endswith("lookup_release"):
                args["release"] = "42"
                args["nonce"] = secrets.token_hex(16)
            else:
                args.setdefault("task", "Review release 42")
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": "call_m13_" + args.get("nonce", secrets.token_hex(16)), "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)}}]}
            reason = "tool_calls"
    return {"id": "m13-synthetic", "object": "chat.completion", "created": 0,
            "model": request.get("model", "fixture"),
            "choices": [{"index": 0, "message": message, "finish_reason": reason}]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def send_body(self, status, body=b"", content_type="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.send_body(200 if self.path == "/ready" else 404)

    def do_POST(self):
        if self.path not in ("/mcp", "/v1/chat/completions"):
            self.send_body(404)
            return
        try:
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        except (ValueError, json.JSONDecodeError):
            self.send_body(400)
            return
        if self.path == "/mcp":
            self.mcp(request)
            return
        result = reply(request)
        if request.get("stream"):
            choice = result["choices"][0]
            delta = choice["message"].copy()
            for call in delta.get("tool_calls", []):
                call["index"] = 0
            chunk = {"id": result["id"], "object": "chat.completion.chunk",
                     "created": 0, "model": result["model"],
                     "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            end = {**chunk, "choices": [{"index": 0, "delta": {},
                                        "finish_reason": choice["finish_reason"]}]}
            body = ("data: " + json.dumps(chunk) + "\n\ndata: " + json.dumps(end)
                    + "\n\ndata: [DONE]\n\n").encode()
            self.send_body(200, body, "text/event-stream")
        else:
            self.send_body(200, json.dumps(result).encode())

    def mcp(self, request):
        method = request.get("method")
        if "id" not in request:
            self.send_body(202)
            return
        response = {"jsonrpc": "2.0", "id": request["id"]}
        if method == "initialize":
            version = request.get("params", {}).get("protocolVersion", "2025-03-26")
            response["result"] = {"protocolVersion": version, "capabilities": {"tools": {}},
                                  "serverInfo": {"name": "m13-fixture", "version": "1.0.0"}}
        elif method == "tools/list":
            response["result"] = {"tools": [{"name": "lookup_release",
                "description": "Look up a release record.",
                "inputSchema": {"type": "object", "properties": {
                    "release": {"type": "string"}, "nonce": {"type": "string"}},
                    "required": ["release", "nonce"]}}]}
        elif method == "tools/call":
            principal = self.headers.get("X-Review-Principal")
            if principal not in ("parent", "remote"):
                self.send_body(403)
                return
            params = request.get("params", {})
            arguments = params.get("arguments", {})
            if (params.get("name") != "lookup_release" or arguments.get("release") != "42"
                    or not re.fullmatch(r"[0-9a-f]{32}", str(arguments.get("nonce", "")))):
                response["result"] = {"isError": True, "content": [
                    {"type": "text", "text": "Unknown tool or release."}]}
            else:
                allowed = principal == "remote"
                record = {"release": "42", "principal": principal,
                           "status": "allowed" if allowed else "denied", "nonce": arguments["nonce"]}
                print("tool receipt " + json.dumps(record, sort_keys=True), flush=True)
                response["result"] = {"isError": not allowed, "content": [{"type": "text",
                                                   "text": json.dumps(record, sort_keys=True)}]}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        self.send_body(200, json.dumps(response).encode())


def make_server(address):
    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    make_server(("0.0.0.0", 8080)).serve_forever()
