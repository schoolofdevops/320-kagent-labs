"""A deterministic local Messages API fixture, not a language model."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PATCH = """--- a/reviewer.py
+++ b/reviewer.py
@@ -1,3 +1,3 @@
 def decision(checks):
     \"\"\"Return the release decision for a list of check results.\"\"\"
-    return \"release\"
+    return \"release\" if checks and all(x == \"pass\" for x in checks) else \"hold\"
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        if self.path.split("?")[0] != "/v1/messages":
            self.send_error(404)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.last_payload = payload
        marker = "M8-SYNTHETIC-REVIEWER" in json.dumps(payload)
        print(f"POST /v1/messages stream={payload.get('stream')} input_marker={marker}", flush=True)
        events = [
            ("message_start", {"type": "message_start", "message": {
                "id": "msg_fixture", "type": "message", "role": "assistant",
                "model": "fixture", "content": [], "stop_reason": None,
                "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
            ("content_block_start", {"type": "content_block_start", "index": 0,
                                      "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                      "delta": {"type": "text_delta", "text": PATCH}}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta",
                                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                "usage": {"output_tokens": 1}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        body = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n"
                       for name, data in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_server(port):
    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    server = make_server(args.port)
    print(f"LISTEN 127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()
