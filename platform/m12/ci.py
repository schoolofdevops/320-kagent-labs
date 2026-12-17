"""Bounded A2A v1 client for the M12 synthetic ask-user exercise."""
import copy
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

HITL = "https://kagent.dev/extensions/hitl/v1"
QUESTION = "Which release environment?"


class LostReply(RuntimeError):
    """A deliberately discarded response; recover by reading the task."""


class Client:
    def __init__(self, agent, user, context, receipt, *, base_url="http://127.0.0.1:18093", timeout=120):
        if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", agent):
            raise ValueError("invalid agent name")
        if not isinstance(user, str) or not user or not isinstance(context, str) or not context:
            raise ValueError("user and context are required")
        url = urllib.parse.urlsplit(base_url)
        if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost", "::1") or url.path not in ("", "/") or url.query or url.fragment or url.username:
            raise ValueError("only a loopback HTTP endpoint is supported")
        self.agent, self.user, self.context = agent, user, context
        self.path, self.timeout = Path(receipt), timeout
        self.url = base_url.rstrip("/") + "/agents/kagent/" + agent

    def _save(self, data):
        fd, name = tempfile.mkstemp(prefix=".m12-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(data, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def _load(self):
        data = json.loads(self.path.read_text())
        if (data.get("version") != 1 or data.get("agent") != self.agent
                or data.get("user") != self.user or data.get("context_id") != self.context
                or data.get("endpoint") != self.url
                or not isinstance(data.get("task_id"), str) or not data["task_id"]
                or not isinstance(data.get("question_id"), str) or not data["question_id"]):
            raise ValueError("receipt scope or identifiers do not match")
        return data

    def _rpc(self, method, params):
        request_id = str(uuid.uuid4())
        body = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}).encode()
        request = urllib.request.Request(self.url, body, headers={
            "Content-Type": "application/json", "A2A-Version": "1.0",
            "X-User-Id": self.user, "A2A-Extensions": HITL})
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            result = json.load(response)
        if result.get("jsonrpc") != "2.0" or result.get("id") != request_id or "error" in result or not isinstance(result.get("result"), dict):
            raise ValueError("invalid or failed JSON-RPC response")
        value = result["result"]
        if method == "SendMessage":
            value = value.get("task")
            if not isinstance(value, dict):
                raise ValueError("SendMessage did not return a task")
        return value

    def _check_task(self, task, task_id=None):
        if not isinstance(task.get("id"), str) or not task["id"] or task.get("contextId") != self.context or (task_id is not None and task["id"] != task_id):
            raise ValueError("task or context correlation mismatch")
        if not isinstance(task.get("status"), dict) or not isinstance(task["status"].get("state"), str):
            raise ValueError("missing current task status")

    def _check_request(self, request):
        questions = request.get("questions")
        if (request.get("type") != "ask_user_request"
                or not isinstance(request.get("id"), str) or not request["id"]
                or not isinstance(questions, list) or len(questions) != 1
                or not isinstance(questions[0], dict)
                or questions[0].get("question") != QUESTION
                or questions[0].get("choices") != ["staging", "production"]
                or questions[0].get("multiple") is not False
                or request.get("nested") is not None):
            raise ValueError("unexpected or unsupported HITL request")

    def start(self, text):
        if self.path.exists():
            raise ValueError("receipt already exists; do not submit another task")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("message text required")
        message = {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                   "contextId": self.context, "parts": [{"text": text}]}
        task = self._rpc("SendMessage", {"message": message})
        self._check_task(task)
        status = task["status"]
        if status["state"] != "TASK_STATE_INPUT_REQUIRED":
            raise ValueError("task is not input-required")
        msg = status.get("message", {})
        metadata = msg.get("metadata", {})
        request = metadata.get(HITL, {})
        if HITL not in msg.get("extensions", []) or not isinstance(request, dict):
            raise ValueError("missing HITL extension")
        self._check_request(request)
        self._save({"version": 1, "agent": self.agent, "user": self.user,
                    "context_id": self.context, "endpoint": self.url, "task_id": task["id"],
                    "question_id": request["id"], "metadata": metadata, "continuation_sent": False})
        return task

    def continue_task(self, *, answer=None, simulate_lost_reply=False):
        data = self._load()
        if data.get("continuation_sent") is not False:
            raise ValueError("continuation already attempted; read task before any further action")
        if answer is None:
            answer = ["staging"]
        if answer != ["staging"] or not isinstance(answer, list):
            raise ValueError("this exercise accepts only the staging decision")
        metadata = copy.deepcopy(data["metadata"])
        request = metadata.get(HITL, {})
        self._check_request(request)
        if request.get("id") != data["question_id"] or request.get("type") != "ask_user_request":
            raise ValueError("receipt question correlation mismatch")
        metadata[HITL] = {"type": "ask_user_response", "id": data["question_id"],
                          "answers": [{"answer": answer}]}
        message = {"messageId": str(uuid.uuid4()), "role": "ROLE_USER",
                   "taskId": data["task_id"], "contextId": self.context,
                   "parts": [{"text": "staging"}], "extensions": [HITL], "metadata": metadata}
        data["continuation_sent"] = True
        self._save(data)
        task = self._rpc("SendMessage", {"message": message})
        self._check_task(task, data["task_id"])
        if simulate_lost_reply:
            raise LostReply("response discarded after server replied; use GetTask")
        return task

    def get_task(self):
        data = self._load()
        task = self._rpc("GetTask", {"id": data["task_id"]})
        self._check_task(task, data["task_id"])
        return task
