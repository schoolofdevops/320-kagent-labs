"""Deterministic model responses for the M12 ask-user experiment."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def reply(request):
    messages = request["messages"]
    answer = next((m.get("content", "") for m in reversed(messages)
                   if m.get("role") == "tool"), None)
    if answer is None:
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_m12_environment",
                "type": "function",
                "function": {
                    "name": "ask_user",
                    "arguments": json.dumps({"questions": [{
                        "question": "Which release environment?",
                        "choices": ["staging", "production"],
                    }]}),
                },
            }],
        }
        reason = "tool_calls"
    else:
        message = {"role": "assistant", "content": f"Release environment: {answer}"}
        reason = "stop"
    return {
        "id": "m12-synthetic",
        "object": "chat.completion",
        "created": 0,
        "model": request["model"],
        "choices": [{"index": 0, "message": message, "finish_reason": reason}],
    }


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        self.send_response(200 if self.path == "/ready" else 404)
        self.end_headers()

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        result = reply(request)
        if request.get("stream"):
            choice = result["choices"][0]
            delta = choice["message"].copy()
            for call in delta.get("tool_calls", []):
                call["index"] = 0
            chunk = {"id": result["id"], "object": "chat.completion.chunk",
                     "created": 0, "model": result["model"],
                     "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
            end = {"id": result["id"], "object": "chat.completion.chunk",
                   "created": 0, "model": result["model"],
                   "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]}
            body = ("data: " + json.dumps(chunk) + "\n\ndata: " + json.dumps(end)
                    + "\n\ndata: [DONE]\n\n").encode()
            content_type = "text/event-stream"
        else:
            body = json.dumps(result).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(address):
    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    make_server(("0.0.0.0", 8080)).serve_forever()
