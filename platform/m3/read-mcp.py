"""Call the lab's Deployment reader through a loopback port-forward."""

import json
import sys
from urllib.request import Request, urlopen


def main():
    target = sys.argv[1]
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    def call(method, params, request_id=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            message["id"] = request_id
        request = Request(
            "http://127.0.0.1:18084/mcp",
            json.dumps(message).encode(),
            headers,
        )
        with urlopen(request, timeout=15) as response:
            if session_id := response.headers.get("Mcp-Session-Id"):
                headers["Mcp-Session-Id"] = session_id
            if request_id is None:
                return None
            if response.headers.get_content_type() == "text/event-stream":
                for line in response:
                    if line.startswith(b"data: "):
                        reply = json.loads(line[6:])
                        if reply.get("id") == request_id:
                            return reply["result"]
                raise RuntimeError(f"No reply to {method}")
            return json.load(response)["result"]

    opened = call("initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "agenthub-lab", "version": "1"},
    }, 1)
    headers["MCP-Protocol-Version"] = opened["protocolVersion"]
    call("notifications/initialized", {})
    result = call("tools/call", {
        "name": "k8s_get_resource_yaml",
        "arguments": {
            "resource_type": "deployments.apps",
            "resource_name": target,
            "namespace": "checkout",
        },
    }, 2)
    for item in result["content"]:
        print(item["text"])
    return int(result.get("isError", False))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 read-mcp.py DEPLOYMENT")
    raise SystemExit(main())
