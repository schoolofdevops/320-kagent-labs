"""Disposable synthetic receiver; never logs request headers or bodies."""
import json
import http.client
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def safe_path(path):
    path = path.split("?", 1)[0]
    return path if path in ("/v1/messages", "/denied/v1/messages") else "other"


def make_receiver(address, expected_key):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == "/ready" else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("content-length", "0"))
            self.rfile.read(length)
            valid = self.headers.get("x-api-key") == expected_key
            self.server.events.append({"path": self.path, "credential_valid": valid})
            events = [
                ("message_start", {"type": "message_start", "message": {
                    "id": "msg_fixture", "type": "message", "role": "assistant",
                    "model": "fixture", "content": [], "stop_reason": None,
                    "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
                ("content_block_start", {"type": "content_block_start", "index": 0,
                                         "content_block": {"type": "text", "text": ""}}),
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "text_delta", "text": "Synthetic response"}}),
                ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                ("message_delta", {"type": "message_delta",
                                   "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                   "usage": {"output_tokens": 1}}),
                ("message_stop", {"type": "message_stop"}),
            ]
            body = ("".join(f"event: {name}\ndata: {json.dumps(data)}\n\n"
                            for name, data in events).encode() if valid
                    else b'{"error":"synthetic rejection"}')
            self.send_response(200 if valid else 401)
            self.send_header("Content-Type", "text/event-stream" if valid else "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(address, Handler)
    server.events = []
    return server


def make_gateway(address, receiver_host, receiver_port, denied_port=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            healthy = self.path == "/ready"
            for port in (receiver_port, denied_port):
                if port is None:
                    continue
                conn = http.client.HTTPConnection(receiver_host, port, timeout=2)
                try:
                    conn.request("GET", "/ready")
                    response = conn.getresponse()
                    response.read()
                    healthy = healthy and response.status == 200
                except OSError:
                    healthy = False
                finally:
                    conn.close()
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("content-length", "0")))
            destination = (receiver_host, denied_port) if denied_port is not None and self.path.startswith("/denied/") else (receiver_host, receiver_port)
            allowed_destinations = {(receiver_host, receiver_port)}
            if destination not in allowed_destinations:
                self.server.events.append({"path": self.path, "forwarded": False, "destination": "second"})
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            connection = http.client.HTTPConnection(*destination, timeout=5)
            try:
                connection.request("POST", self.path, body, {
                    "x-api-key": self.headers.get("x-api-key", ""),
                    "content-type": self.headers.get("content-type", "application/json"),
                })
                response = connection.getresponse()
                data = response.read()
                self.server.events.append({"path": self.path, "forwarded": True})
                self.send_response(response.status)
                self.send_header("Content-Type", response.getheader("Content-Type", "application/octet-stream"))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            finally:
                connection.close()

    server = ThreadingHTTPServer(address, Handler)
    server.events = []
    return server


def serve_fixture():
    class LoggedEvents(list):
        def __init__(self, source):
            super().__init__()
            self.source = source

        def append(self, event):
            super().append(event)
            path = safe_path(event["path"])
            safe = {key: value for key, value in event.items() if key != "path"}
            print(json.dumps({"source": self.source, "path": path, **safe}),
                  flush=True)

    servers = [
        make_receiver(("127.0.0.1", 8081), "m10-synthetic-key"),
        make_receiver(("127.0.0.1", 8082), "m10-synthetic-key"),
        make_gateway(("0.0.0.0", 8080), "127.0.0.1", 8081, denied_port=8082),
    ]
    for server, name in zip(servers, ("receiver-allowed", "receiver-denied", "gateway")):
        server.events = LoggedEvents(name)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    print("M10 fixture ready", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    serve_fixture()
