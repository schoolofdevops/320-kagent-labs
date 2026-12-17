"""Checkpoint boundary with explicit ownership evidence and guarded cleanup."""

import json
import os
from pathlib import Path
import subprocess
import time
import uuid

import control


def list_tags(base):
    if (not isinstance(base, list) or len(base) != 5 or base[0] != "kubectl"
            or base[1] != "--kubeconfig" or not base[2]
            or base[3] != "--context" or not base[4]):
        raise ValueError("explicit kubectl kubeconfig and context required")
    args = ["kubectl-ate", *base[1:], "get", "tags", "-A", "-o", "json"]
    result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=30)
    obj = json.loads(result.stdout)
    if not isinstance(obj, dict) or set(obj) - {"tags"}:
        raise ValueError("unrecognized Tag list")
    tags = obj.get("tags", [])
    if not isinstance(tags, list) or any(not isinstance(t, dict) for t in tags):
        raise ValueError("invalid Tag list")
    return tags


class checkpoint:
    def __init__(self, runtime, session_id, head_task_id, evidence):
        self.runtime = runtime
        self.source, self.head = session_id, head_task_id
        self.path = Path(evidence) / "checkpoint.json"
        self.active = Path(evidence) / "checkpoint-active.json"
        self.data = {"session_id": session_id, "head_task_id": head_task_id,
                     "create_request_id": str(uuid.uuid4()), "forks": [],
                     "phase": "new"}
        self.id = self.name = None
        self.tag = None
        self.client = None

    def _save(self, initial=False):
        data = json.dumps(self.data, indent=2) + "\n"
        if initial:
            with self.path.open("x") as f:
                os.chmod(self.path, 0o600)
                f.write(data)
        else:
            temp = self.path.with_name(self.path.name + ".tmp-" + uuid.uuid4().hex)
            with temp.open("x") as f:
                os.chmod(temp, 0o600)
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)

    def _tag(self):
        matches = [t for t in list_tags(self.runtime.base)
                   if isinstance(t.get("metadata"), dict)
                   and t["metadata"].get("name") == "checkpoint-" + self.id]
        if len(matches) != 1:
            raise RuntimeError("checkpoint Tag missing or ambiguous")
        meta = matches[0]["metadata"]
        if not isinstance(meta.get("uid"), str) or not meta["uid"] or not meta.get("atespace"):
            raise RuntimeError("checkpoint Tag identity incomplete")
        return {"name": meta["name"], "uid": meta["uid"], "atespace": meta["atespace"]}

    def __enter__(self):
        self.client = control.Client(self.runtime.port, self.runtime.user)
        with self.active.open("x") as f:
            os.chmod(self.active, 0o600)
            json.dump(self.data, f)
            f.flush()
            os.fsync(f.fileno())
        try:
            self._save(initial=True)
        except BaseException:
            self.active.unlink()
            raise
        self.data["phase"] = "create_requested"
        self._save()
        for attempt in range(60):
            try:
                item = self.client.create_checkpoint(self.source, self.head, self.data["create_request_id"])
                break
            except control.ControlError as exc:
                if exc.reason != "KAGENT_CHECKPOINT_SNAPSHOT_PENDING" or attempt == 59:
                    raise
                time.sleep(1)
        self.id = item.get("id")
        try:
            if str(uuid.UUID(self.id)) != self.id:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise RuntimeError("invalid checkpoint ID")
        self.data.update(checkpoint_id=self.id, phase="created")
        self._save()
        current = self.client.get_checkpoint(self.id)
        if (current.get("id") != self.id or current.get("session_id") != self.source
                or current.get("head_task_id") != self.head
                or current.get("state") != "CHECKPOINT_STATE_READY"
                or not current.get("name")):
            raise RuntimeError("checkpoint boundary identity or readiness mismatch")
        self.name = current["name"]
        self.tag = self._tag()
        self.data.update(name=self.name, tag=self.tag, phase="ready")
        self._save()
        return self

    def fork(self):
        request = str(uuid.uuid4())
        record = {"request_id": request, "phase": "requested"}
        self.data["forks"].append(record)
        self._save()
        item = self.client.fork(self.id, request)
        sid = item.get("id")
        try:
            if str(uuid.UUID(sid)) != sid or sid == self.source:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise RuntimeError("invalid fork ID")
        record.update(id=sid, phase="received")
        self._save()
        self.runtime.adopt(sid)
        record["phase"] = "adopted"
        self._save()
        return sid

    def __exit__(self, exc_type, exc, tb):
        for record in reversed(self.data["forks"]):
            if record["phase"] != "adopted":
                raise RuntimeError("fork outcome or ownership uncertain; manual recovery required") from exc
            self.runtime.delete_session(record["id"])
            record["phase"] = "deleted"
            self._save()
        if self._tag() != self.tag:
            raise RuntimeError("checkpoint Tag identity changed; refusing deletion") from exc
        self.data["phase"] = "delete_requested"
        self._save()
        self.client.delete_checkpoint(self.id)
        self.data["phase"] = "checkpoint_deleted"
        self._save()
        matches = [t for t in list_tags(self.runtime.base)
                   if isinstance(t.get("metadata"), dict)
                   and t["metadata"].get("name") == self.tag["name"]]
        if matches:
            raise RuntimeError("checkpoint Tag absence not confirmed") from exc
        if any(item.get("id") == self.id for item in self.client.list_checkpoints(self.source)):
            raise RuntimeError("checkpoint absence not confirmed") from exc
        self.data["phase"] = "cleaned"
        self._save()
        self.active.unlink()
        return False
