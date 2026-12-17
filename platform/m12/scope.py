"""Loopback-only application fixture gate, not an authentication boundary."""
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LIMIT = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@contextmanager
def gate(upstream, agent, user, context):
    target = urllib.parse.urlsplit(upstream)
    if (target.scheme != "http" or target.hostname not in ("localhost", "127.0.0.1", "::1")
            or target.path not in ("", "/") or target.query or target.fragment
            or target.username or target.password):
        raise ValueError("upstream must be a loopback HTTP origin")
    if (not isinstance(agent, str) or not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", agent)
            or not isinstance(user, str) or not user or not isinstance(context, str) or not context):
        raise ValueError("agent, user and context are required")
    path = "/agents/kagent/" + agent
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body=b""):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            with lock:
                method = "invalid"
                try:
                    if self.path != path or self.headers.get_all("X-User-Id") != [user]:
                        raise ValueError()
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > LIMIT or self.headers.get("Transfer-Encoding"):
                        raise ValueError()
                    body = self.rfile.read(length)
                    request = json.loads(body)
                    method = request.get("method")
                    params = request.get("params")
                    if request.get("jsonrpc") != "2.0" or "id" not in request or not isinstance(params, dict):
                        raise ValueError()
                    if method == "SendMessage":
                        message = params.get("message")
                        if not isinstance(message, dict) or message.get("contextId") != context:
                            raise ValueError()
                        if server.task is None:
                            if server.initial_attempted or "taskId" in message:
                                raise ValueError()
                            server.initial_attempted = True
                        elif message.get("taskId") != server.task:
                            raise ValueError()
                    elif method == "GetTask":
                        if server.task is None or params.get("id") != server.task:
                            raise ValueError()
                    else:
                        raise ValueError()
                except (ValueError, TypeError, AttributeError, json.JSONDecodeError):
                    server.events.append({"outcome": "denied", "method": method if method in ("SendMessage", "GetTask") else "invalid"})
                    self.reply(403)
                    return

                headers = {"Content-Type": "application/json", "X-User-Id": user}
                if method == "SendMessage" and "taskId" in params["message"]:
                    message = params["message"]
                    hitl = message.get("metadata", {}).get("https://kagent.dev/extensions/hitl/v1", {})
                    if (isinstance(hitl, dict) and hitl.get("type") == "ask_user_response"
                            and isinstance(hitl.get("id"), str)
                            and hitl.get("answers") == [{"answer": ["staging"]}]):
                        server.continuations.append({
                            "task_id": message["taskId"], "context_id": message["contextId"],
                            "question_id": hitl["id"], "answers": hitl["answers"], "type": hitl["type"]})
                for name in ("A2A-Version", "A2A-Extensions"):
                    values = self.headers.get_all(name, [])
                    if len(values) == 1:
                        headers[name] = values[0]
                outgoing = urllib.request.Request(upstream.rstrip("/") + path, body, headers=headers)
                server.events.append({"outcome": "forwarded", "method": method})
                try:
                    with opener.open(outgoing, timeout=120) as response:
                        raw = response.read(LIMIT + 1)
                    if len(raw) > LIMIT:
                        raise ValueError()
                    result = json.loads(raw)
                    value = result.get("result")
                    task = value.get("task") if method == "SendMessage" and isinstance(value, dict) else value
                    if (result.get("jsonrpc") != "2.0" or result.get("id") != request["id"]
                            or not isinstance(task, dict) or not isinstance(task.get("id"), str)
                            or not task["id"] or task.get("contextId") != context
                            or (server.task is not None and task["id"] != server.task)):
                        raise ValueError()
                    if server.task is None:
                        server.task = task["id"]
                    self.reply(200, raw)
                except (OSError, ValueError, TypeError, AttributeError):
                    self.reply(502)

        def do_GET(self):
            self.reply(403)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.events, server.task, server.initial_attempted, server.continuations = [], None, False, []
    server.url = "http://127.0.0.1:" + str(server.server_port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
