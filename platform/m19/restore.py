"""Standalone synthetic SQLite schema upgrade and backup recovery drill."""

import hashlib
import shutil
import sqlite3
import tempfile
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def v2_read(db):
    return db.execute("SELECT id, title, status FROM tasks ORDER BY id").fetchall()


def run(root):
    root = Path(root)
    live = root / "live"
    backup = root / "backup"
    restored = root / "restored"
    for directory in (live / "workspace", backup / "workspace", restored / "workspace"):
        directory.mkdir(parents=True)
    original = b"original workspace\n"
    (live / "workspace/notes.txt").write_bytes(original)
    with sqlite3.connect(live / "tasks.db") as db:
        db.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
        db.executemany("INSERT INTO tasks VALUES (?, ?)", [(1, "review release"), (2, "check policy")])
        db.commit()
        with sqlite3.connect(backup / "tasks.db") as snapshot:
            db.backup(snapshot)
        shutil.copyfile(live / "workspace/notes.txt", backup / "workspace/notes.txt")
        print("backup: v1 SQLite snapshot + workspace bytes")
        try:
            v2_read(db)
        except sqlite3.OperationalError as error:
            if "no such column: status" not in str(error):
                raise
            print(f"v2 before migration: rejected ({error})")
        else:
            raise RuntimeError("v2 reader unexpectedly accepted v1 schema")
        db.execute("ALTER TABLE tasks ADD COLUMN status TEXT NOT NULL DEFAULT 'pending'")
        db.commit()
        expected = [(1, "review release", "pending"), (2, "check policy", "pending")]
        if v2_read(db) != expected:
            raise RuntimeError("migration changed original tasks")
        print("v2 after migration: accepted; original IDs [1, 2] retained")
        db.execute("INSERT INTO tasks VALUES (3, 'later task', 'pending')")
        db.commit()
    (live / "workspace/later.txt").write_bytes(b"after backup\n")
    print("after backup: live task 3 and later.txt added")

    with sqlite3.connect(backup / "tasks.db") as source, sqlite3.connect(restored / "tasks.db") as target:
        source.backup(target)
    shutil.copyfile(backup / "workspace/notes.txt", restored / "workspace/notes.txt")
    with sqlite3.connect(restored / "tasks.db") as db:
        rows = db.execute("SELECT id, title FROM tasks ORDER BY id").fetchall()
    if rows != [(1, "review release"), (2, "check policy")]:
        raise RuntimeError("restored task records do not match")
    restored_file = restored / "workspace/notes.txt"
    if restored_file.read_bytes() != original or digest(restored_file) != digest(backup / "workspace/notes.txt"):
        raise RuntimeError("restored workspace differs from backup")
    if (restored / "workspace/later.txt").exists():
        raise RuntimeError("post-backup file unexpectedly restored")
    print("restore: separate location; task IDs [1, 2]")
    print(f"workspace notes.txt SHA-256: {digest(restored_file)} (backup matches)")
    print("post-backup task and file: absent")
    print("scope: synthetic simulation, not a kagent upgrade or production restore")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="m19-restore-") as directory:
        run(Path(directory))
