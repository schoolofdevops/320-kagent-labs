"""Run the native, offline skill and context exercise inside the fixture container."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer


def session_id(stream):
    for line in stream.splitlines():
        event = json.loads(line)
        if event.get("type") == "system" and event.get("subtype") == "init":
            value = event.get("session_id")
            if isinstance(value, str) and value:
                return value
    raise ValueError("session init not found")


def require_tool_result(stream, tool_id, expected, is_error):
    for line in stream.splitlines():
        event = json.loads(line)
        if event.get("type") != "user":
            continue
        content = event.get("message", {}).get("content", [])
        if not isinstance(content, list):
            continue
        for item in content:
            if (item.get("type") == "tool_result" and item.get("tool_use_id") == tool_id
                    and bool(item.get("is_error", False)) == is_error
                    and expected.lower() in json.dumps(item.get("content", "")).lower()):
                return item.get("content", "")
    raise ValueError(f"expected tool result not found: {tool_id}")


def require_context(events, history):
    if not events:
        raise ValueError("no context requests captured")
    before = events[0]
    if not before["current"] or before["history"] != history or before["workspace"]:
        raise ValueError("unexpected initial context markers")
    for index, after in enumerate(events):
        if after["workspace"]:
            if (index == 0 or "read_workspace" not in after["tool_results"]
                    or any("read_workspace" in e["tool_results"] for e in events[:index])
                    or not after["current"] or after["history"] != history):
                raise ValueError("workspace marker and tool result do not coincide")
            return before, after
    raise ValueError("workspace marker did not reach endpoint after read")


def denial_excerpt(content):
    expected = "EACCES: permission denied, open '/tmp/repos/forbidden/secret.txt'"
    if isinstance(content, str) and expected in content:
        return expected
    raise ValueError("expected filesystem denial excerpt not found")


def print_context(label, before, after):
    for stage, event in (("before", before), ("after", after)):
        print(f"{label} {stage}: history={str(event['history']).lower()} "
              f"current={str(event['current']).lower()} workspace={str(event['workspace']).lower()}")


def require_skill_observation(events, tool_id):
    if not events or events[0]["skill_body"]:
        raise ValueError("skill body was not absent in initial request")
    for index, event in enumerate(events):
        if event["skill_body"]:
            if (tool_id not in event["tool_results"] or
                    any(tool_id in e["tool_results"] for e in events[:index])):
                raise ValueError("skill marker and tool result do not coincide")
            return
    raise ValueError("skill body not observed in request")


def diagnostic(exc):
    allowed = {
        "skill body was not absent in initial request",
        "skill body not observed in request",
        "skill marker and tool result do not coincide",
        "workspace marker and tool result do not coincide",
        "expected filesystem denial excerpt not found",
        "repository sessions are not distinct",
        "session init not found",
        "no context requests captured",
        "unexpected initial context markers",
        "workspace marker did not reach endpoint after read",
        "forbidden fixture is readable",
        "Claude CLI failed",
        "Claude turn did not complete",
        "skill SHA-256 mismatch",
        "exercise must run as nonroot",
    }
    allowed.update(f"expected tool result not found: {x}" for x in
                   ("skill_a", "skill_b", "read_a", "read_b", "read_forbidden", "read_workspace"))
    if isinstance(exc, ValueError) and str(exc) in allowed:
        return str(exc)
    if isinstance(exc, subprocess.TimeoutExpired):
        return "Claude CLI timed out"
    if isinstance(exc, OSError):
        return "fixture file, server, or executable unavailable"
    return "unexpected or invalid exercise data"


def require_forbidden(path):
    try:
        with open(path, "rb"):
            pass
    except PermissionError:
        return
    raise ValueError("forbidden fixture is readable")


def invoke(prompt, session=None):
    command = ["/fixture/claude", "-p", "--verbose", "--output-format", "stream-json",
               "--permission-mode", "bypassPermissions", "--tools", "Skill,Read",
               "--plugin-dir", "/fixture/plugin", "--model", "fixture"]
    if session:
        command += ["--resume", session]
    command.append(prompt)
    env = {
        "HOME": "/tmp/home", "PATH": "/usr/local/bin:/usr/bin:/bin", "TERM": "dumb",
        "LANG": "C.UTF-8", "ANTHROPIC_BASE_URL": "http://127.0.0.1:18091",
        "ANTHROPIC_API_KEY": "synthetic-fixture-key", "DISABLE_TELEMETRY": "1",
        "DISABLE_ERROR_REPORTING": "1", "DISABLE_NONESSENTIAL_MODEL_CALLS": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    }
    result = subprocess.run(command, cwd="/tmp", env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if result.returncode:
        raise ValueError("Claude CLI failed")
    events = [json.loads(line) for line in result.stdout.splitlines()]
    if not any(e.get("type") == "result" and not e.get("is_error", True) for e in events):
        raise ValueError("Claude turn did not complete")
    return result.stdout


def verify_skill():
    expected = "c18bad1841528f69e4c5f45d5fe4c49c124074cdbc5807a38434c89e729349f9"
    actual = hashlib.sha256(Path("/fixture/plugin/skills/review/SKILL.md").read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError("skill SHA-256 mismatch")


def run(mode):
    from fixture import Handler
    verify_skill()
    if os.geteuid() == 0:
        raise ValueError("exercise must run as nonroot")
    server = ThreadingHTTPServer(("127.0.0.1", 18091), Handler)
    server.observations = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        if mode == "core":
            start = len(server.observations)
            first = invoke("REVIEW-A")
            session_a = session_id(first)
            require_tool_result(first, "skill_a", "Launching skill", False)
            require_skill_observation(server.observations[start:], "skill_a")
            print("repository A skill: body absent then present")
            require_tool_result(first, "read_a", "REPO-A-PASS", False)
            print("repository A: REPO-A-PASS")
            require_forbidden("/tmp/repos/forbidden/secret.txt")
            start = len(server.observations)
            b = invoke("REVIEW-B HISTORY-M11")
            session_b = session_id(b)
            if session_a == session_b:
                raise ValueError("repository sessions are not distinct")
            require_tool_result(b, "skill_b", "Launching skill", False)
            require_skill_observation(server.observations[start:], "skill_b")
            print("repository B skill: body absent then present")
            require_tool_result(b, "read_b", "REPO-B-FAIL", False)
            require_tool_result(b, "read_b", "READ-FORBIDDEN", False)
            print("repository B: REPO-B-FAIL")
            denied = require_tool_result(b, "read_forbidden", "permission denied", True)
            print(f"uid: {os.geteuid()}")
            print(f"forbidden read: {denial_excerpt(denied)}")
            start = len(server.observations)
            follow = invoke("CURRENT-M11 READ-WORKSPACE", session_b)
            require_tool_result(follow, "read_workspace", "WORKSPACE-M11", False)
            before, after = require_context(server.observations[start:], history=True)
            print_context("resumed", before, after)
        else:
            start = len(server.observations)
            fresh = invoke("CURRENT-M11 READ-WORKSPACE")
            require_tool_result(fresh, "read_workspace", "WORKSPACE-M11", False)
            before, after = require_context(server.observations[start:], history=False)
            print_context("fresh", before, after)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("core", "fresh"))
    args = parser.parse_args()
    try:
        run(args.mode)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"M11 exercise failed: {diagnostic(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
