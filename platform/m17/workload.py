"""M17 actor and tool fixture; all decisions are correlated by request ID."""
import json
import os
import re
import ssl
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import policy

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def validate(target, request_id):
    if target not in policy.TEAMS or not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise ValueError("invalid target or request ID")


def lookup(target, request_id):
    validate(target, request_id)
    team, namespace = os.environ["TEAM"], os.environ["NAMESPACE"]
    if team not in policy.TEAMS:
        raise ValueError("invalid team")
    with open(SA_DIR + "/token") as token_file:
        token = token_file.read().strip()
    context = ssl.create_default_context(cafile=SA_DIR + "/ca.crt")
    host = os.environ["KUBERNETES_SERVICE_HOST"]
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    url = f"https://{host}:{port}/api/v1/namespaces/{namespace}/configmaps/{target}-release"
    request = Request(url, headers={"Authorization": "Bearer " + token})
    status, release = 200, None
    try:
        with urlopen(request, context=context, timeout=5) as response:
            release = json.loads(response.read())["data"]["release"]
        if not isinstance(release, str):
            raise ValueError("invalid release")
    except HTTPError as error:
        if error.code != 403:
            raise
        try:
            body = json.loads(error.read())
            message = body["message"]
            valid = (body.get("kind") == "Status" and body.get("reason") == "Forbidden"
                     and isinstance(message, str)
                     and f'system:serviceaccount:{namespace}:{team}-tool"' in message
                     and f'"{target}-release"' in message)
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise error
        status = 403
    return dict(request_id=request_id, tool=team + "-tool", target=target,
                status=status, release=release)


def call(destination, target, request_id):
    validate(target, request_id)
    team = os.environ["TEAM"]
    if team not in policy.TEAMS:
        raise ValueError("invalid team")
    decision = policy.egress(team, destination)
    result = None
    if decision == "allow":
        url = f"http://{destination}:8080/lookup/{target}/{request_id}"
        try:
            with urlopen(url, timeout=5) as response:
                result = json.loads(response.read())
                http_status = getattr(response, "status", 200)
        except HTTPError as error:
            if error.code != 403:
                raise
            http_status = error.code
            result = json.loads(error.read())
        if (not isinstance(result, dict)
                or set(result) != {"request_id", "tool", "target", "status", "release"}
                or result["request_id"] != request_id or result["tool"] != destination
                or result["target"] != target or type(result["status"]) is not int
                or result["status"] != http_status
                or not ((result["status"] == 200 and isinstance(result["release"], str))
                        or (result["status"] == 403 and result["release"] is None))):
            raise ValueError("invalid tool receipt")
    elif decision != "deny":
        raise ValueError("invalid egress decision")
    return dict(request_id=request_id, actor=team + "-actor", destination=destination,
                target=target, egress=decision, tool_result=result)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            return
        parts = self.path.split("/")
        if len(parts) != 4 or parts[1] != "lookup":
            self.send_error(404)
            return
        try:
            receipt = lookup(parts[2], parts[3])
        except ValueError:
            self.send_error(400)
            return
        except Exception:
            self.send_error(500)
            return
        payload = json.dumps(receipt)
        print(payload, flush=True)
        self.send_response(receipt["status"])
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode())


def main():
    if sys.argv[1:] == ["serve"]:
        HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
    elif len(sys.argv) == 5 and sys.argv[1] == "call":
        print(json.dumps(call(*sys.argv[2:])), flush=True)
    else:
        raise ValueError("usage: workload.py serve | call DESTINATION TARGET REQUEST_ID")


if __name__ == "__main__":
    main()
