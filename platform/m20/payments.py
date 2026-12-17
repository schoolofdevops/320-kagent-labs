"""Generate the standalone synthetic payments staging fixture."""
import re


def fixture_source(commit: str) -> str:
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("commit must be 40 lowercase hexadecimal characters")
    return "PINNED_COMMIT = " + repr(commit) + "\n" + _SOURCE


_SOURCE = r'''
import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply(request):
    messages = request.get("messages", [])
    latest_user = next ( (i for i in range(len(messages) - 1, -1, -1)
                          if messages[i].get("role") == "user"), -1)
    user = str(messages[latest_user].get("content", "")) if latest_user >= 0 else ""
    pattern = r"(?<![\w-])Review payments-17 commit " + PINNED_COMMIT + r"(?![\w-])"
    if not re.search(pattern, user):
        message = {"role": "assistant", "content": "Invalid payments review request."}
        reason = "stop"
    else:
        answer = next((m.get("content") for m in reversed(messages[latest_user + 1:])
                       if m.get("role") == "tool"), None)
        if answer is not None:
            message = {"role": "assistant", "content": "Received lookup record: " +
                       (answer if isinstance(answer, str) else json.dumps(answer))}
            reason = "stop"
        else:
            tools = [t.get("function", {}) for t in request.get("tools", [])
                     if t.get("type") == "function"]
            selected = next((t for t in tools if t.get("name", "").endswith("lookup_release")), None)
            if selected is None:
                message = {"role": "assistant", "content": "No lookup tool was offered."}
                reason = "stop"
            else:
                nonce = secrets.token_hex(16)
                args = {"release": "payments-17", "commit": PINNED_COMMIT, "nonce": nonce}
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_m20_" + nonce, "type": "function",
                    "function": {"name": selected["name"], "arguments": json.dumps(args)}}]}
                reason = "tool_calls"
    return {"id": "m20-synthetic", "object": "chat.completion", "created": 0,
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
            response["result"] = {
                "protocolVersion": request.get("params", {}).get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "m20-fixture", "version": "1.0.0"}}
        elif method == "tools/list":
            response["result"] = {"tools": [{"name": "lookup_release",
                "description": "Look up the pinned synthetic payments release.",
                "inputSchema": {"type": "object", "properties": {
                    "release": {"type": "string"}, "commit": {"type": "string"},
                    "nonce": {"type": "string"}},
                    "required": ["release", "commit", "nonce"]}}]}
        elif method == "tools/call":
            params = request.get("params", {})
            args = params.get("arguments", {})
            if (not isinstance(args, dict) or params.get("name") != "lookup_release"
                    or args.get("release") != "payments-17" or args.get("commit") != PINNED_COMMIT
                    or not isinstance(args.get("nonce"), str)
                    or not re.fullmatch(r"[0-9a-f]{32}", args["nonce"])):
                response["result"] = {"isError": True, "content": [
                    {"type": "text", "text": "Invalid lookup request."}]}
            else:
                record = {"release": "payments-17", "commit": PINNED_COMMIT,
                          "nonce": args["nonce"], "actual": 17, "decision": "approve"}
                print(json.dumps({**record, "traceparent": self.headers.get("traceparent")},
                                 sort_keys=True), flush=True)
                response["result"] = {"content": [
                    {"type": "text", "text": json.dumps(record, sort_keys=True)}]}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        self.send_body(200, json.dumps(response).encode())


def make_server(address):
    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    make_server(("0.0.0.0", 8080)).serve_forever()
'''
