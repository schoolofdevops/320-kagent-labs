"""Small MCP control client for the pinned kagent controller."""

import json
import urllib.request


class ControlError(RuntimeError):
    """The controller did not return a usable success response."""

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, port, user):
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("invalid port")
        if not isinstance(user, str) or not user or "\n" in user or "\r" in user:
            raise ValueError("invalid user")
        self.url = f"http://127.0.0.1:{port}/mcp"
        self.user = user
        self.session = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        result = self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                          "clientInfo": {"name": "m14", "version": "1"}})
        if result.get("protocolVersion") != "2025-03-26":
            raise ControlError("unexpected MCP protocol version")

    def _rpc(self, method, params):
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        headers = {
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "X-User-Id": self.user,
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        request = urllib.request.Request(self.url, data=data, headers=headers)
        with self.opener.open(request, timeout=30) as response:
            if method == "initialize":
                self.session = response.headers.get("Mcp-Session-Id")
            body = response.read().decode("utf-8")
            if response.headers.get_content_type() == "text/event-stream":
                events = [line[5:].lstrip() for line in body.splitlines() if line.startswith("data:")]
                if len(events) != 1:
                    raise ControlError("unexpected MCP event stream")
                body = events[0]
            elif response.headers.get_content_type() != "application/json":
                raise ControlError("unexpected MCP content type")
        try:
            message = json.loads(body)
            if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                    or message.get("id") != 1 or "error" in message
                    or not isinstance(message.get("result"), dict)):
                raise ControlError("invalid or unsuccessful MCP response")
            return message["result"]
        except (ValueError, TypeError) as exc:
            raise ControlError("invalid MCP JSON") from exc

    def _call(self, name, arguments):
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError") is True or result.get("isError", False) is not False:
            meta = result.get("_meta")
            reason = meta.get("kagent.dev/error-reason") if isinstance(meta, dict) else None
            if not isinstance(reason, str) or not reason:
                content = result.get("content")
                texts = [x.get("text") for x in content
                         if isinstance(x, dict) and x.get("type") == "text"] if isinstance(content, list) else []
                reason = texts[0][:2048] if len(texts) == 1 and isinstance(texts[0], str) else None
            raise ControlError(f"{name} returned a tool error", reason=reason)
        payload = result.get("structuredContent")
        if payload is None:
            texts = [item.get("text") for item in result.get("content", [])
                     if isinstance(item, dict) and item.get("type") == "text"]
            if len(texts) != 1 or not isinstance(texts[0], str):
                raise ControlError("missing structured tool result")
            try:
                payload = json.loads(texts[0])
            except ValueError as exc:
                raise ControlError("invalid tool result JSON") from exc
        if not isinstance(payload, dict):
            raise ControlError("tool result is not an object")
        return payload

    @staticmethod
    def _object(payload, key):
        value = payload.get(key)
        if not isinstance(value, dict):
            raise ControlError(f"missing {key} object")
        return value

    def create_checkpoint(self, session_id, head_task_id, request_id):
        return self._object(self._call("create_session_checkpoint", {
            "session_id": session_id, "expected_head_task_id": head_task_id, "request_id": request_id}), "checkpoint")

    def get_checkpoint(self, checkpoint_id):
        return self._object(self._call("get_session_checkpoint", {"checkpoint_id": checkpoint_id}), "checkpoint")

    def list_checkpoints(self, session_id):
        result = self._call("list_session_checkpoints", {"session_id": session_id})
        if result.get("next_page_token"):
            raise ControlError("checkpoint list is paginated")
        checkpoints = result.get("checkpoints")
        if checkpoints is None and "checkpoints" in result:
            return []
        if not isinstance(checkpoints, list) or not all(isinstance(x, dict) for x in checkpoints):
            raise ControlError("invalid checkpoint list")
        return checkpoints

    def fork(self, checkpoint_id, request_id):
        return self._object(self._call("fork_session", {"checkpoint_id": checkpoint_id, "request_id": request_id}), "session")

    def delete_checkpoint(self, checkpoint_id):
        result = self._call("delete_session_checkpoint", {"checkpoint_id": checkpoint_id})
        if result.get("checkpoint_id") != checkpoint_id:
            raise ControlError("checkpoint deletion identity mismatch")
        return result

    def delete_session(self, session_id):
        session = self._object(self._call("delete_session", {"session_id": session_id}), "session")
        if session.get("id") != session_id:
            raise ControlError("session deletion identity mismatch")
        return session
