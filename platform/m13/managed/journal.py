"""Durable, private recovery state for a single managed run."""
import json
import os
import tempfile
from pathlib import Path


class Journal:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        return json.loads(self.path.read_text())

    def write(self, data):
        fd, name = tempfile.mkstemp(prefix=".journal-", dir=self.path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump(data, stream, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def intent(self, kind, identity):
        data = self.read()
        if data["pending"] is not None or kind not in ("object", "session"):
            raise ValueError("unresolved creation intent")
        data["pending"] = {"type": kind, **identity}
        self.write(data)

    def confirm(self, identity):
        data = self.read()
        pending = data["pending"]
        if not pending or any(identity.get(k) != v for k, v in pending.items() if k != "type"):
            raise ValueError("creation identity mismatch")
        required = "uid" if pending["type"] == "object" else "id"
        if not isinstance(identity.get(required), str) or not identity[required]:
            raise ValueError("creation identity missing")
        data[{"object": "objects", "session": "sessions"}[pending["type"]]].append(identity)
        data["pending"] = None
        self.write(data)
