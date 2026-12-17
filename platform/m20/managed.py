"""Capture a managed Payments review after the local CI recovery."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "../m15"))
sys.path.insert(0, str(HERE))
import resources
import runtime


def system_prompt(commit):
    return ("Review payments-17 at commit " + commit
            + ". Use lookup_release to obtain the release evidence.")


@contextmanager
def payment_resources(commit):
    import payments
    original = resources.resources

    def factory(name):
        objects = original(name, fixture_code=payments.fixture_source(commit))
        agent = next(obj for obj in objects if obj["kind"] == "Agent")
        agent["spec"]["template"]["inline"]["systemPrompt"] = system_prompt(commit)
        return objects

    resources.resources = factory
    try:
        yield
    finally:
        resources.resources = original


def has_export(text, task_id, trace_id):
    found = set()
    for line in text.splitlines():
        try:
            item = json.loads(line)
            if (isinstance(item, dict) and item.get("trace_id") == trace_id
                    and isinstance(item.get("attributes"), dict)
                    and item["attributes"].get("a2a.task.id") == task_id):
                found.add(item.get("name"))
        except (ValueError, TypeError):
            continue
    return {"a2a.request", "execute_tool lookup_release"} <= found


def wait_export(rt, task_id, trace_id, timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        text = rt.logs("collector")
        if has_export(text, task_id, trace_id):
            return text
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("matching collector spans missing")
        time.sleep(min(1, remaining))


def prepared_revision(rt, commit, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        agent = json.loads(runtime.command(
            rt.base + ["-n", "kagent", "get", "agent", rt.agent, "-o", "json"]))
        runtime.delete_options(agent, rt.agent, rt.agent_uid)
        status = agent.get("status", {})
        meta = agent["metadata"]
        revision = status.get("desiredRevision")
        if (revision and status.get("latestSuccessfulRevision") == revision
                and status.get("observedGeneration") == meta.get("generation")
                and isinstance(meta.get("generation"), int)
                and any(c.get("type") == "Ready" and c.get("status") == "True"
                        for c in status.get("conditions", []))
                and agent.get("spec", {}).get("template", {}).get("inline", {}).get(
                    "systemPrompt") == system_prompt(commit)):
            return revision
        if time.monotonic() >= deadline:
            raise TimeoutError("Agent revision, generation or prompt not ready")
        time.sleep(1)


def session_pin(rt, sid):
    user = rt.session_owner(rt.sessions[sid])
    session = json.loads(runtime.command(
        rt.session_api(user) + ["agent", "session", "get", sid]))["session"]
    rt._validate_session(session, sid, user)
    pin = session.get("preparedRevision")
    if not isinstance(pin, str) or not pin:
        raise ValueError("Session has no prepared revision")
    return pin


def write(path, text):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)


def capture(rt, out, commit):
    if any((out / name).exists() or (out / name).is_symlink()
           for name in ("task.json", "collector.log", "fixture.log", "deployment.json")):
        raise FileExistsError("managed capture evidence already exists")
    revision = prepared_revision(rt, commit)
    sid = rt.create_session()
    pin = session_pin(rt, sid)
    if pin != revision:
        raise ValueError("Session pin does not match prepared revision")
    trace = secrets.token_hex(16)
    task = rt.send(sid, "Review payments-17 commit " + commit,
                   traceparent="00-" + trace + "-" + secrets.token_hex(8) + "-01")
    runtime.task_check(task, sid)
    task_id = task["id"]
    write(out / "task.json", json.dumps(task, indent=2) + "\n")
    collector = wait_export(rt, task_id, trace)
    write(out / "collector.log", collector)
    write(out / "fixture.log", rt.logs("fixture"))
    deployment = dict(release="payments-17", commit=commit, revision=revision,
                      session_id=sid, initial_pin=pin, task_id=task_id,
                      trace_id=trace, agent=rt.agent)
    write(out / "deployment.json", json.dumps(deployment, indent=2) + "\n")
    print(f"payments-17 commit={commit} revision={revision} session={sid} task={task_id} trace={trace}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kubeconfig")
    parser.add_argument("context")
    parser.add_argument("core", type=Path)
    parser.add_argument("--anchor", required=True)
    parser.add_argument("--port", type=int, default=18130)
    args = parser.parse_args(argv)
    core = args.core.resolve(strict=True)
    subprocess.run([sys.executable, "-B", str(HERE / "verify.py"), str(core)],
                   check=True, timeout=120)
    rows = json.loads((core / "ci.json").read_text(encoding="utf-8"))
    commit = rows[-1]["commit"]
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("invalid recovered commit")
    out = core / "managed"
    out.mkdir(mode=0o700)
    with payment_resources(commit):
        with runtime.runtime(args.kubeconfig, args.context, args.anchor, out, args.port) as rt:
            capture(rt, out, commit)


if __name__ == "__main__":
    main()
