"""Offline synthetic OpenAI and MCP endpoints for observing release lookups."""
import json
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply(request):
    messages = request.get("messages", [])
    latest_user = next((i for i in range(len(messages) - 1, -1, -1)
                        if messages[i].get("role") == "user"), -1)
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
            user = str(messages[latest_user].get("content", "")) if latest_user >= 0 else ""
            markers = list(re.finditer(r"\bmode\b", user, re.IGNORECASE))
            match = re.search(r"\bmode=(fast|slow|empty|fail)(?=\s|$)", user)
            if markers and (len(markers) != 1 or not match):
                message = {"role": "assistant", "content": "Invalid mode. Use mode=fast, mode=slow, mode=empty or mode=fail."}
                reason = "stop"
            else:
                nonce = secrets.token_hex(16)
                args = {"release": "42", "nonce": nonce, "mode": match.group(1) if match else "fast"}
                message = {"role": "assistant", "content": None, "tool_calls": [{
                    "id": "call_m15_" + nonce, "type": "function",
                    "function": {"name": selected["name"], "arguments": json.dumps(args)}}]}
                reason = "tool_calls"
    return {"id": "m15-synthetic", "object": "chat.completion", "created": 0,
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
                "serverInfo": {"name": "m15-fixture", "version": "1.0.0"}}
        elif method == "tools/list":
            response["result"] = {"tools": [{"name": "lookup_release",
                "description": "Look up release 42 using a controlled execution mode.",
                "inputSchema": {"type": "object", "properties": {
                    "release": {"type": "string"}, "nonce": {"type": "string"},
                    "mode": {"type": "string", "enum": ["fast", "slow", "empty", "fail"]}},
                    "required": ["release", "nonce", "mode"]}}]}
        elif method == "tools/call":
            params = request.get("params", {})
            args = params.get("arguments", {})
            mode = args.get("mode")
            if (params.get("name") != "lookup_release" or args.get("release") != "42"
                    or not re.fullmatch(r"[0-9a-f]{32}", str(args.get("nonce", "")))
                    or mode not in ("fast", "slow", "empty", "fail")):
                response["result"] = {"isError": True, "content": [
                    {"type": "text", "text": "Invalid lookup request."}]}
            else:
                start = time.monotonic_ns()
                if mode == "slow":
                    time.sleep(0.65)
                end = time.monotonic_ns()
                failed = mode == "fail"
                record = {"release": "42", "nonce": args["nonce"], "mode": mode,
                          "status": "failed" if failed else "ok",
                          "result_count": None if failed else (0 if mode == "empty" else 1)}
                receipt = {**record, "start_monotonic_ns": start, "end_monotonic_ns": end,
                           "duration_ns": end - start,
                           "traceparent": self.headers.get("traceparent"),
                           "tracestate": self.headers.get("tracestate")}
                print(json.dumps(receipt, sort_keys=True), flush=True)
                response["result"] = {"isError": failed, "content": [
                    {"type": "text", "text": json.dumps(record, sort_keys=True)}]}
        else:
            response["error"] = {"code": -32601, "message": "Method not found"}
        self.send_body(200, json.dumps(response).encode())


def make_server(address):
    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    make_server(("0.0.0.0", 8080)).serve_forever()
