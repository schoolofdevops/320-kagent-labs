"""Isolated, journalled M15 managed runtime."""
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

KINDS = {
    "ConfigMap": ("/api/v1", "configmaps"),
    "Secret": ("/api/v1", "secrets"),
    "Service": ("/api/v1", "services"),
    "Deployment": ("/apis/apps/v1", "deployments"),
    "ModelConfig": ("/apis/api.kagent.dev/v1alpha3", "modelconfigs"),
    "Agent": ("/apis/api.kagent.dev/v1alpha3", "agents"),
    "Harness": ("/apis/api.kagent.dev/v1alpha3", "harnesses"),
    "RemoteMCPServer": ("/apis/api.kagent.dev/v1alpha3", "remotemcpservers"),
}
CREATE_MARKER = "agenthub.example.invalid/m15-create"


def session_user(name, request):
    if not isinstance(request, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", request):
        raise ValueError("invalid session request")
    return name + "-" + request.replace("-", "") + "@example.invalid"
DELETE_CONFLICT = (
    "Error: delete Session: work is active or pending; stop active turns or use --force, "
    "and retry any pending lifecycle operation: rpc error: code = Aborted desc = "
    "begin Session operation: session has an active checkpoint or idle lifecycle operation: resource conflict"
)


def command(args, data=None, timeout=120):
    return subprocess.run(args, input=data, text=True, capture_output=True,
                          check=True, timeout=timeout).stdout


def validate_anchor(anchor, context, uid):
    run = anchor.get("run", "")
    if (not re.fullmatch(r"kind-agenthub-[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", context)
            or not re.fullmatch(r"m12-[0-9a-f]{16}", run)
            or anchor.get("user") != run + "@example.invalid"
            or anchor.get("context") != context or not uid or anchor.get("clusterUID") != uid):
        raise ValueError("M12 cluster anchor mismatch")


def validate_resources(objects, name):
    if not re.fullmatch(r"m15-[0-9a-f]{16}", name) or not isinstance(objects, list) or not objects:
        raise ValueError("invalid resource factory output")
    seen = set()
    for obj in objects:
        kind, meta = obj.get("kind"), obj.get("metadata", {})
        if (kind not in KINDS or kind in seen or meta.get("name") != name
                or meta.get("namespace") != "kagent"
                or meta.get("labels", {}).get("m15-run") != name):
            raise ValueError("resource factory ownership mismatch")
        seen.add(kind)
    if "Agent" not in seen:
        raise ValueError("resource factory must provide an Agent")
    return objects


def delete_options(obj, name, uid):
    meta = obj["metadata"]
    if (meta.get("name") != name or meta.get("namespace") != "kagent"
            or meta.get("uid") != uid or meta.get("labels", {}).get("m15-run") != name):
        raise ValueError("object identity changed; refuse cleanup")
    return {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def rpc(port, agent, user, method, params, *, traceparent=None):
    ident = str(uuid.uuid4())
    body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params}).encode()
    headers = {"Content-Type": "application/json", "A2A-Version": "1.0", "X-User-Id": user}
    if traceparent is not None:
        headers["traceparent"] = traceparent
    req = urllib.request.Request(f"http://127.0.0.1:{port}/agents/kagent/{agent}", body, headers=headers)
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(req, timeout=300) as response:
        result = json.load(response)
    if result.get("id") != ident or result.get("jsonrpc") != "2.0" or "error" in result:
        raise ValueError("invalid JSON-RPC result")
    return result["result"]


def task_check(task, session):
    if (not isinstance(task, dict) or not task.get("id") or task.get("contextId") != session
            or task.get("status", {}).get("state") != "TASK_STATE_COMPLETED"):
        raise ValueError("task identity or current state mismatch")
    return task


def session_not_found(result):
    return (result.returncode != 0 and result.stderr.strip() ==
            "Error: get Session: rpc error: code = NotFound desc = Session not found")


class ManagedRuntime:
    def __init__(self, base, evidence, port, target):
        self.base, self.out, self.port, self.target = base, Path(evidence), port, target
        self.agent, self.user = target["run"], target["user"]
        self.agent_uid = None
        self.objects, self.sessions, self.pending = [], {}, None
        self.api = ["kagent", "--api-url", f"http://127.0.0.1:{port}", "--gateway-url",
                    f"http://127.0.0.1:{port}", "--user-id", self.user, "-n", "kagent", "-o", "json"]
        self.forward = self.log = None
        self._save()

    def _save(self):
        state = {"target": self.target, "objects": self.objects,
                 "sessions": list(self.sessions.values()), "pending": self.pending}
        fd, path = tempfile.mkstemp(prefix=".journal-", dir=self.out)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(state, stream, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(path, self.out / "journal.json")
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def start(self):
        from resources import resources
        objects = validate_resources(resources(self.agent), self.agent)
        k = self.base + ["-n", "kagent"]
        for obj in objects:
            marker = secrets.token_hex(32)
            obj["metadata"].setdefault("annotations", {})[CREATE_MARKER] = marker
            self.pending = {"type": "object", "kind": obj["kind"], "name": self.agent, "marker": marker}
            self._save()
            created = json.loads(command(k + ["create", "-f", "-", "-o", "json"], json.dumps(obj)))
            uid = created["metadata"]["uid"]
            delete_options(created, self.agent, uid)
            if created["metadata"].get("annotations", {}).get(CREATE_MARKER) != marker:
                raise ValueError("created object marker mismatch")
            self.objects.append({"kind": obj["kind"], "name": self.agent, "uid": uid})
            if obj["kind"] == "Agent":
                self.agent_uid = uid
            self.pending = None
            self._save()
        command(k + ["rollout", "status", f"deployment/{self.agent}", "--timeout=180s"], timeout=210)
        command(k + ["wait", "--for=condition=Ready", f"agent/{self.agent}", "--timeout=300s"], timeout=330)
        self.log = (self.out / "forward.log").open("w")
        self.forward = subprocess.Popen(k + ["port-forward", "--address", "127.0.0.1",
            "service/kagent-controller", f"{self.port}:8083"], stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(30):
            if self.forward.poll() is not None:
                raise RuntimeError("port-forward exited")
            if f"Forwarding from 127.0.0.1:{self.port} " in (self.out / "forward.log").read_text():
                return
            time.sleep(1)
        raise TimeoutError("port-forward not ready")

    def _validate_session(self, session, session_id, user=None):
        if (session.get("id") != session_id or session.get("agent", {}).get("ref") !=
                {"name": self.agent, "namespace": "kagent"}
                or session.get("agent", {}).get("uid") != self.agent_uid
                or (user is not None and session.get("creator") != user)):
            raise ValueError("session identity mismatch")

    def session_api(self, user):
        api = self.api.copy()
        api[api.index("--user-id") + 1] = user
        return api

    def session_owner(self, session):
        return session_user(self.agent, session["request"]) if "request" in session else self.user

    def create_session(self):
        request = str(uuid.uuid4())
        self.pending = {"type": "session", "request": request}
        self._save()
        user = session_user(self.agent, request)
        session = json.loads(command(self.session_api(user) + ["agent", "session", "create", "--agent", self.agent,
                                                "--request-id", request]))["session"]
        sid = session["id"]
        self._validate_session(session, sid, user)
        self.sessions[sid] = {"id": sid, "agent": session["agent"], "request": request}
        self.pending = None
        self._save()
        return sid

    def send(self, session_id, prompt, traceparent=None):
        if session_id not in self.sessions:
            raise ValueError("session not owned")
        user = self.session_owner(self.sessions[session_id])
        message = {"messageId": str(uuid.uuid4()), "contextId": session_id, "role": "ROLE_USER",
                   "parts": [{"text": prompt}]}
        sent = rpc(self.port, self.agent, user, "SendMessage",
                   {"message": message, "configuration": {"blocking": True}}, traceparent=traceparent)
        initial = task_check(sent.get("task"), session_id)
        current = task_check(rpc(self.port, self.agent, user, "GetTask", {"id": initial["id"]}),
                             session_id)
        if current["id"] != initial["id"]:
            raise ValueError("GetTask identity mismatch")
        return current

    def logs(self, container="fixture"):
        return command(self.base + ["-n", "kagent", "logs", f"deployment/{self.agent}", "-c", container])

    def delete_session(self, session_id):
        if session_id not in self.sessions:
            raise ValueError("session not owned")
        record = self.sessions[session_id]
        user = self.session_owner(record)
        api = self.session_api(user)
        deadline = time.monotonic() + 30
        previous_conflict = None
        while True:
            result = subprocess.run(api + ["agent", "session", "get", session_id],
                                    text=True, capture_output=True, timeout=60)
            if result.returncode:
                if not session_not_found(result):
                    raise ValueError("session lookup inconclusive")
                break
            current = json.loads(result.stdout)["session"]
            self._validate_session(current, session_id, user if "request" in record else None)
            agent = json.loads(command(self.base + ["-n", "kagent", "get", "agent", self.agent, "-o", "json"]))
            delete_options(agent, self.agent, self.agent_uid)
            if previous_conflict is not None and time.monotonic() >= deadline:
                raise previous_conflict
            try:
                deleted = json.loads(command(api + ["agent", "session", "delete", session_id, "--force"]))["session"]
            except subprocess.CalledProcessError as exc:
                if not isinstance(exc.stderr, str) or exc.stderr.strip() != DELETE_CONFLICT:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                previous_conflict = exc
                time.sleep(min(1, remaining))
                continue
            if deleted.get("id") != session_id or deleted.get("state") != "RUNTIME_STATE_DELETED":
                raise ValueError("session deletion unconfirmed")
            check = subprocess.run(api + ["agent", "session", "get", session_id],
                                   text=True, capture_output=True, timeout=60)
            if not session_not_found(check):
                raise ValueError("session absence unconfirmed")
            break
        self.sessions.pop(session_id)
        self._save()

    def cleanup(self):
        if self.pending is not None:
            raise ValueError("unknown creation outcome; investigate journal")
        for sid in reversed(list(self.sessions)):
            self.delete_session(sid)
        for item in reversed(self.objects):
            k = self.base + ["-n", "kagent"]
            text = command(k + ["get", item["kind"].lower(), item["name"], "--ignore-not-found", "-o", "json"])
            if text:
                options = delete_options(json.loads(text), item["name"], item["uid"])
                prefix, plural = KINDS[item["kind"]]
                command(self.base + ["delete", "--raw",
                    f"{prefix}/namespaces/kagent/{plural}/{item['name']}", "-f", "-"], json.dumps(options))
                command(k + ["wait", "--for=delete", f"{item['kind'].lower()}/{item['name']}",
                             "--timeout=90s"], timeout=120)
        if any(item["kind"] == "Deployment" for item in self.objects):
            deadline = time.monotonic() + 90
            while True:
                result = json.loads(command(self.base + ["-n", "kagent", "get", "pods,replicasets",
                    "-l", "m15-run=" + self.agent, "-o", "json"], timeout=10))
                items = result["items"]
                if not isinstance(items, list):
                    raise ValueError("invalid descendant inventory")
                if not items:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("run descendants still present")
                time.sleep(min(1, remaining))
        self.objects = []
        self._save()

    def close_forward(self):
        if self.forward:
            self.forward.terminate()
            try:
                self.forward.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.forward.kill()
                self.forward.wait(timeout=10)
        if self.log:
            self.log.close()


@contextmanager
def runtime(kubeconfig, context, anchor, evidence, port):
    if (not isinstance(context, str)
            or not re.fullmatch(r"kind-agenthub-[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", context)
            or not isinstance(port, int) or not 1024 <= port <= 65535):
        raise ValueError("invalid isolated context or port")
    out = Path(evidence).resolve(strict=True)
    if not out.is_dir() or out.stat().st_uid != os.getuid() or any(out.iterdir()):
        raise ValueError("evidence directory must be empty and owned")
    os.chmod(out, 0o700)
    caller = ["kubectl", "--kubeconfig", str(Path(kubeconfig).resolve(strict=True)), "--context", context]
    if context[5:] not in command(["kind", "get", "clusters"]).splitlines():
        raise ValueError("kind cluster not found")
    with tempfile.TemporaryDirectory(prefix="m15-kind-") as tmp:
        private = Path(tmp) / "config"
        private.write_text(command(["kind", "get", "kubeconfig", "--name", context[5:]]))
        private.chmod(0o600)
        base = ["kubectl", "--kubeconfig", str(private), "--context", context]
        for query in (["config", "view", "--minify", "-o", "jsonpath={.clusters[0].cluster.server}"],
                      ["get", "namespace", "kube-system", "-o", "jsonpath={.metadata.uid}"]):
            value = command(caller + query)
            if not value or value != command(base + query):
                raise ValueError("cluster identity mismatch")
        validate_anchor(json.loads(Path(anchor).resolve(strict=True).read_text()), context, value)
        name = "m15-" + secrets.token_hex(8)
        target = {"run": name, "user": name + "@example.invalid", "context": context,
                  "clusterUID": value, "anchor": str(Path(anchor).resolve())}
        instance = ManagedRuntime(base, out, port, target)
        try:
            instance.start()
            yield instance
        finally:
            try:
                instance.cleanup()
            finally:
                instance.close_forward()
