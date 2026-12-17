"""A deterministic, synthetic MCP Streamable HTTP release lookup."""
import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer

VERSION = "2025-06-18"

RECORDS = {"alpha": {"release": "alpha", "decision": "hold"},
           "beta": {"release": "beta", "decision": "release"}}
GRANTS = {"read-alpha": {"alpha", "missing"}, "read-beta": {"beta"}}


def lookup(capability, release):
    if release not in GRANTS.get(capability, set()):
        return {"status": "denied", "release": release}
    if release not in RECORDS:
        return {"status": "empty", "release": release}
    return {"status": "found", "record": RECORDS[release]}


def receipt(request_id, data):
    if not re.fullmatch(r"[a-f0-9]{1,32}", request_id):
        request_id = "unavailable"
    release = data.get("record", {}).get("release", data.get("release", "unknown"))
    return f"receipt id={request_id} release={release} status={data['status']}"


def dispatch(message, capability):
    method = message.get("method")
    result = None
    if method == "initialize":
        result = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "m9-release-lookup", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "release_lookup", "description": "Read a release record",
                             "inputSchema": {"type": "object", "properties": {
                                 "release": {"type": "string"}}, "required": ["release"]}}]}
    elif method == "tools/call":
        params = message.get("params", {})
        arguments = params.get("arguments")
        if (params.get("name") != "release_lookup" or not isinstance(arguments, dict)
                or not isinstance(arguments.get("release"), str)
                or not arguments["release"] or set(arguments) != {"release"}):
            return {"jsonrpc": "2.0", "id": message.get("id"),
                    "error": {"code": -32602, "message": "Invalid tool or arguments"}}
        data = lookup(capability, arguments["release"])
        result = {"content": [{"type": "text", "text": json.dumps(data, sort_keys=True)}],
                  "structuredContent": data, "isError": data["status"] == "denied"}
    else:
        return {"jsonrpc": "2.0", "id": message.get("id"),
                "error": {"code": -32601, "message": "Method not found"}}
    return {"jsonrpc": "2.0", "id": message.get("id"), "result": result}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(405)
        self.send_header("Allow", "POST")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        if self.path != "/mcp":
            self.send_error(404)
            return
        if self.headers.get("Origin"):
            self.send_error(403, "Origin not allowed")
            return
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in GRANTS:
            self.send_error(401, "Unknown capability")
            return
        try:
            message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                self.send_error(400, "Invalid JSON-RPC message")
                return
            if (message.get("method") != "initialize" and
                    self.headers.get("MCP-Protocol-Version") != VERSION):
                self.send_error(400, "Invalid MCP protocol version")
                return
            if message.get("method") == "notifications/initialized":
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            capability = auth[7:]
            result = dispatch(message, capability)
            if message.get("method") == "tools/call" and "result" in result:
                print(receipt(self.headers.get("X-M9-Request-ID", ""),
                              result["result"]["structuredContent"]), flush=True)
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ValueError, KeyError, TypeError):
            self.send_error(400)


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
