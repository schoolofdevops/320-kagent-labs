"""Minimal JSON-response MCP client; capabilities are synthetic fixtures."""
import json
import sys
import urllib.error
import urllib.request
import uuid

VERSION = "2025-06-18"


class ProtocolError(Exception):
    pass


def send(url, capability, method, params=None, ident=None, version=None, request_id=None):
    payload = {"jsonrpc": "2.0", "method": method}
    if ident is not None:
        payload["id"] = ident
    if params is not None:
        payload["params"] = params
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": "Bearer " + capability}
    if version:
        headers["MCP-Protocol-Version"] = version
    if request_id:
        headers["X-M9-Request-ID"] = request_id
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=4) as response:
        body = response.read()
        if ident is None:
            if response.status != 202 or body:
                raise ProtocolError("notification must return empty HTTP 202")
            return None
        if response.headers.get_content_type() != "application/json":
            raise ProtocolError("unsupported response content type (JSON only)")
        try:
            value = json.loads(body)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProtocolError("invalid JSON response") from exc
        if not isinstance(value, dict) or value.get("jsonrpc") != "2.0" or value.get("id") != ident:
            raise ProtocolError("invalid JSON-RPC response")
        if "error" in value:
            raise ProtocolError("JSON-RPC error: " + str(value["error"].get("message")))
        if "result" not in value:
            raise ProtocolError("missing result")
        return value["result"]


def main():
    url, release = sys.argv[1:3]
    capability = sys.argv[3] if len(sys.argv) > 3 else "read-alpha"
    request_id = uuid.uuid4().hex[:12]
    init = send(url, capability, "initialize", {"protocolVersion": VERSION,
                "capabilities": {}, "clientInfo": {"name": "m9", "version": "1"}}, 1)
    version = init.get("protocolVersion")
    if version != VERSION:
        raise ProtocolError("unsupported negotiated version")
    print("initialize: " + version, flush=True)
    send(url, capability, "notifications/initialized", version=version)
    tools = send(url, capability, "tools/list", {}, 2, version)
    names = [item["name"] for item in tools["tools"]]
    if "release_lookup" not in names:
        raise ProtocolError("release_lookup not listed")
    print("tools/list: " + ", ".join(names), flush=True)
    result = send(url, capability, "tools/call", {"name": "release_lookup",
                  "arguments": {"release": release}}, 3, version, request_id)
    data = result["structuredContent"]
    if json.loads(result["content"][0]["text"]) != data:
        raise ProtocolError("structured and text results differ")
    status = data["status"]
    if result.get("isError") != (status == "denied"):
        raise ProtocolError("inconsistent tool error")
    record = data.get("record", {})
    print(f"tools/call: status={status} release={record.get('release', data.get('release'))}"
          + (f" decision={record['decision']}" if "decision" in record else ""), flush=True)
    print("request-id: " + request_id, flush=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        print(f"HTTP error: {exc.code}", flush=True)
        sys.exit(3)
    except (ProtocolError, KeyError, TypeError, ValueError) as exc:
        print("protocol error:", exc, flush=True)
        sys.exit(4)
    except (urllib.error.URLError, OSError) as exc:
        print("endpoint unreachable:", exc, flush=True)
        sys.exit(2)
