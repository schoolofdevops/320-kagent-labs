"""Disposable local receiver for demonstrating an external effect."""

import json
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing


APPLICATION_ID = 0x4D313452


class Ledger:
    def __init__(self, path):
        self.path = Path(path).resolve()
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            self._validate()
        else:
            os.close(fd)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                db.execute("CREATE TABLE approvals (sequence INTEGER PRIMARY KEY, "
                           "operation_id TEXT NOT NULL UNIQUE, release TEXT NOT NULL)")

    @classmethod
    def open_existing(cls, path):
        ledger = cls.__new__(cls)
        ledger.path = Path(path).resolve()
        ledger._validate()
        return ledger

    def _connect_readonly(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)

    def _validate(self):
        try:
            with closing(self._connect_readonly()) as db:
                identity = db.execute("PRAGMA application_id").fetchone()[0]
                columns = db.execute("PRAGMA table_info(approvals)").fetchall()
                if identity != APPLICATION_ID or [c[1] for c in columns] != [
                    "sequence", "operation_id", "release"
                ]:
                    raise ValueError("not an M14 receiver database")
        except sqlite3.Error as exc:
            raise ValueError("not an existing M14 receiver database") from exc

    def apply(self, operation_id, release="42"):
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError("operation_id must be a nonempty string")
        if not isinstance(release, str) or not release:
            raise ValueError("release must be a nonempty string")
        self._validate()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO approvals (operation_id, release) VALUES (?, ?) "
                       "ON CONFLICT(operation_id) DO NOTHING", (operation_id, release))
            stored = db.execute("SELECT release FROM approvals WHERE operation_id = ?",
                                (operation_id,)).fetchone()[0]
            if stored != release:
                raise ValueError("operation_id already used with a different release")

    def read(self):
        self._validate()
        with closing(self._connect_readonly()) as db:
            row = db.execute("SELECT operation_id, release FROM approvals "
                             "ORDER BY sequence DESC LIMIT 1").fetchone()
            count = db.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        return {"latest": {"operation_id": row[0], "release": row[1]} if row else None,
                "update_count": count}


def main():
    if len(sys.argv) != 3 or sys.argv[2] != "read":
        raise SystemExit("usage: external.py <path> read")
    try:
        print(json.dumps(Ledger.open_existing(sys.argv[1]).read(), sort_keys=True,
                         separators=(",", ":")))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
