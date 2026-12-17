"""Recover an interrupted owned checkpoint without creating new resources."""

import json
import os
from pathlib import Path
import tempfile
import uuid

import boundary
import control


def _uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def _save(path, data):
    fd, name = tempfile.mkstemp(prefix=".checkpoint-recovery-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _tag_matches(base, tag):
    matches = [item["metadata"] for item in boundary.list_tags(base)
               if isinstance(item.get("metadata"), dict)
               and item["metadata"].get("name") == tag["name"]]
    if len(matches) > 1:
        raise ValueError("ambiguous Tag")
    if matches:
        value = matches[0]
        if any(value.get(k) != tag[k] for k in ("name", "uid", "atespace")):
            raise ValueError("Tag identity changed")
    return bool(matches)


def _fork_absent(client, sid):
    result = client._call("list_sessions", {"all_states": True})
    sessions = result.get("sessions")
    if sessions is None and "sessions" in result:
        sessions = []
    if (not isinstance(sessions, list) or any(not isinstance(s, dict) or not s.get("id") for s in sessions)
            or result.get("next_page_token")):
        raise ValueError("session inventory inconclusive")
    if any(s["id"] == sid for s in sessions):
        raise ValueError("fork still visible")


def resume(runtime):
    """Finish a recorded checkpoint cleanup; retain the guard on uncertainty."""
    directory = Path(runtime.out)
    active_path, journal_path = directory / "checkpoint-active.json", directory / "checkpoint.json"
    if not active_path.exists():
        return
    active_bytes = active_path.read_bytes()
    active = json.loads(active_bytes)
    journal = json.loads(journal_path.read_text())
    if not isinstance(active, dict) or not isinstance(journal, dict):
        raise ValueError("invalid checkpoint records")
    for key in ("session_id", "head_task_id", "create_request_id"):
        if not _uuid(active.get(key)) or active[key] != journal.get(key):
            raise ValueError("checkpoint intent identity mismatch")
    source, head = active["session_id"], active["head_task_id"]
    source_record = runtime.sessions.get(source)
    if (not isinstance(source_record, dict) or source_record.get("id") != source
            or not isinstance(source_record.get("agent"), dict)
            or not source_record["agent"].get("uid")
            or not isinstance(source_record["agent"].get("ref"), dict)
            or not source_record["agent"]["ref"].get("name")
            or not source_record["agent"]["ref"].get("namespace")):
        raise ValueError("source ownership unconfirmed")
    cp = journal.get("checkpoint_id")
    tag = journal.get("tag")
    phase = journal.get("phase")
    if (not _uuid(cp) or not isinstance(tag, dict) or tag.get("name") != "checkpoint-" + cp
            or not isinstance(tag.get("uid"), str) or not tag["uid"]
            or not isinstance(tag.get("atespace"), str) or not tag["atespace"]
            or not isinstance(journal.get("name"), str) or not journal["name"]
            or phase not in ("ready", "delete_requested", "checkpoint_deleted", "cleaned")):
        raise ValueError("unknown checkpoint creation or identity")
    forks = journal.get("forks")
    if not isinstance(forks, list):
        raise ValueError("invalid fork journal")
    seen = set()
    for item in forks:
        if (not isinstance(item, dict) or item.get("phase") not in ("received", "adopted", "deleted")
                or not _uuid(item.get("id")) or item["id"] == source
                or item["id"] in seen or not _uuid(item.get("request_id"))):
            raise ValueError("fork ownership uncertain")
        seen.add(item["id"])
        owned = runtime.sessions.get(item["id"])
        if owned is not None and (owned.get("id") != item["id"] or owned.get("agent") != source_record["agent"]):
            raise ValueError("fork ownership mismatch")
        if item["phase"] == "received" and (owned is None or getattr(runtime, "pending", object()) is not None):
            raise ValueError("received fork adoption unconfirmed")
        if item["phase"] == "deleted" and owned is not None:
            raise ValueError("deleted fork still owned")

    client = control.Client(runtime.port, runtime.user)
    listed = client.list_checkpoints(source)
    matches = [c for c in listed if c.get("id") == cp]
    if len(matches) > 1:
        raise ValueError("ambiguous checkpoint")
    tag_present = _tag_matches(runtime.base, tag)
    if matches:
        current = client.get_checkpoint(cp)
        if (current.get("id") != cp or current.get("session_id") != source
                or current.get("head_task_id") != head or current.get("name") != journal["name"]
                or current.get("state") != "CHECKPOINT_STATE_READY" or not tag_present
                or phase in ("checkpoint_deleted", "cleaned")):
            raise ValueError("checkpoint identity or Tag mismatch")
    elif tag_present or phase == "ready":
        raise ValueError("checkpoint or Tag absence inconclusive")

    if any(item["phase"] == "received" for item in forks):
        if not matches:
            raise ValueError("received fork requires active checkpoint")
        for item in forks:
            if item["phase"] == "received":
                item["phase"] = "adopted"
        _save(journal_path, journal)

    for item in reversed(forks):
        if item["phase"] == "adopted":
            if item["id"] in runtime.sessions:
                runtime.delete_session(item["id"])
            else:
                _fork_absent(client, item["id"])
            item["phase"] = "deleted"
            _save(journal_path, journal)
    if matches:
        journal["phase"] = "delete_requested"
        _save(journal_path, journal)
        client.delete_checkpoint(cp)
    journal["phase"] = "checkpoint_deleted"
    _save(journal_path, journal)
    if any(item.get("id") == cp for item in client.list_checkpoints(source)):
        raise ValueError("checkpoint absence unconfirmed")
    if _tag_matches(runtime.base, tag):
        raise ValueError("Tag absence unconfirmed")
    journal["phase"] = "cleaned"
    _save(journal_path, journal)
    if active_path.read_bytes() != active_bytes:
        raise ValueError("active guard changed")
    active_path.unlink()
