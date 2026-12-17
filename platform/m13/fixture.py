#!/usr/bin/env python3
"""Local architecture fixture, not a kagent or A2A conformance implementation."""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener

GRANTS = {"parent-grant": "parent", "reviewer-grant": "remote-reviewer"}
RECORD = {"release": "release-42", "status": "candidate", "updates": 0}
MARKER = "m13 fixture v2\n"


def check_python(version):
    if version < (3, 9):
        raise RuntimeError("M13 requires Python 3.9 or newer")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("fixture redirects are forbidden")


def init_state(parent=None):
    parent = Path(parent or tempfile.gettempdir()).resolve(strict=True)
    state = Path(tempfile.mkdtemp(prefix="m13-state-", dir=str(parent)))
    (state / ".m13-owned").write_text(MARKER)
    return state


def validate_state(state):
    state = Path(state)
    if (not state.is_absolute() or state != state.resolve()
            or not state.name.startswith("m13-state-") or not state.is_dir()
            or state.stat().st_mode & 0o077):
        raise ValueError("use the exact private M13 state directory printed by init")
    marker = state / ".m13-owned"
    if marker.is_symlink() or not marker.is_file() or marker.read_text() != MARKER:
        raise ValueError("M13 ownership marker missing or invalid")
    release = state / "release.json"
    if release.is_symlink() or (release.exists() and not release.is_file()):
        raise ValueError("release state must be a regular file, not a symlink")
    if any(p.name not in (".m13-owned", "release.json") for p in state.iterdir()):
        raise ValueError("unexpected files in M13 state directory; nothing removed")
    return release


def reset_state(state):
    release = validate_state(state)
    if release.exists():
        release.unlink()
    # The marker and directory remain so an interrupted reset is repeatable.
    return state


def request(url, grant, payload=None, timeout=1):
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("fixture endpoints must use localhost HTTP")
    data = None if payload is None else json.dumps(payload).encode()
    req = Request(url, data=data, headers={"Authorization": "Bearer " + grant,
                                           "Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({}), NoRedirect()).open(req, timeout=timeout) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


@contextmanager
def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass


def lookup_handler(record):
    class Lookup(Handler):
        def do_GET(self):
            principal = GRANTS.get(self.headers.get("Authorization", "").removeprefix("Bearer "))
            expected = self.path.split("?")[0]
            if expected not in ("/shared/release-42", "/remote/release-42"):
                return self.reply(404, {"error": "not found"})
            if principal != {"/shared/release-42": "parent",
                             "/remote/release-42": "remote-reviewer"}[expected]:
                return self.reply(403, {"error": "caller denied"})
            if self.path.endswith("?slow=1"):
                time.sleep(0.2)
            self.reply(200, {"record": record, "principal": principal})
    return Lookup


def remote_handler(lookup_url):
    class Remote(Handler):
        def do_POST(self):
            if self.path != "/a2a/review":
                return self.reply(404, {"error": "not found"})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body.get("record") != "release-42":
                return self.reply(400, {"error": "unknown record"})
            status, result = request(lookup_url + "/remote/release-42", "reviewer-grant")
            passed = (status == 200 and result["record"]["release"] == "release-42"
                      and result["record"]["status"] == "candidate")
            self.reply(status, {"task": "independent-test", "lookup": result,
                                "test": "passed" if passed else "failed"})
    return Remote


def coordinate(stage, state, actor):
    if stage not in ("withhold", "approve") or (stage == "approve" and actor != "release-operator"):
        raise ValueError("approval requires the separate release-operator")
    path = validate_state(state)
    current = json.loads(path.read_text()) if path.exists() else {
        "record": RECORD.copy(), "completed": False}
    if current["completed"]:
        if current.get("decision") != "approve" or not current.get("approved_by"):
            raise ValueError("completed record lacks its decision or actor")
        if stage != "approve":
            raise ValueError("decision already completed; inspect the record or reset this state before starting again")
        return {"replayed": True, "record": current["record"],
                "decision": current["decision"], "approved_by": current["approved_by"]}
    if current["record"] != RECORD:
        raise ValueError("unexpected candidate record")
    with serve(lookup_handler(current["record"])) as lookup:
        with serve(remote_handler(lookup)) as remote:
            attempts = 0
            for slow in (True, False):
                attempts += 1
                try:
                    shared_status, shared = request(lookup + "/shared/release-42" +
                                        ("?slow=1" if slow else ""), "parent-grant",
                                        timeout=0.05 if slow else 1)
                    break
                except (TimeoutError, socket.timeout, URLError):
                    if not slow:
                        raise
            wrong, _ = request(lookup + "/remote/release-42", "parent-grant")
            remote_status, independent = request(remote + "/a2a/review", "parent-grant",
                                      {"record": "release-42"})
    if (shared_status != 200 or shared != {"record": RECORD, "principal": "parent"}
            or wrong != 403 or remote_status != 200
            or independent.get("task") != "independent-test"
            or independent.get("test") != "passed"
            or independent.get("lookup") != {"record": RECORD, "principal": "remote-reviewer"}):
        raise RuntimeError("lookup, denial, principal or independent test failed")
    result = {"proposal": "approve release-42", "independent_test": independent["test"],
              "shared_principal": shared["principal"],
              "remote_principal": independent["lookup"]["principal"],
              "wrong_caller": wrong, "read_attempts": attempts,
              "decision": stage, "record": current["record"]}
    if stage == "approve":
        current["record"]["status"] = "approved"
        current["record"]["updates"] += 1
        current["completed"] = True
        current["decision"] = stage
        current["approved_by"] = actor
        result["approved_by"] = actor
        result["replayed"] = False
    if path.exists():
        path.write_text(json.dumps(current) + "\n")
    else:
        with path.open("x") as output:
            output.write(json.dumps(current) + "\n")
    return result


def main():
    check_python(sys.version_info[:2])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decision", choices=("init", "reset", "withhold", "approve"))
    parser.add_argument("--state", type=Path,
                        help="disposable directory for this fixture only")
    parser.add_argument("--actor",
                        help="simulated actor; approval requires release-operator")
    args = parser.parse_args()
    if args.decision == "init":
        if args.state is not None or args.actor is not None:
            parser.error("init takes no state or actor")
        print(init_state())
        return
    if args.state is None or not str(args.state).strip():
        parser.error("--state must be the path printed by init")
    if args.decision == "reset":
        if args.actor is not None:
            parser.error("reset takes no actor")
        print("Reset complete; retained private state directory:", reset_state(args.state))
        return
    if not args.actor:
        parser.error("--actor is required")
    if args.decision == "approve" and args.actor != "release-operator":
        parser.error("approval requires the separate release-operator")
    print(json.dumps(coordinate(args.decision, args.state, args.actor), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
