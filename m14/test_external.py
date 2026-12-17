import importlib.util
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch


SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "platform/m14/external.py"


class ExternalTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = pathlib.Path(self.temp.name) / "receiver.sqlite"

    def ledger(self):
        self.assertTrue(SCRIPT.is_file(), "receiver fixture is missing")
        spec = importlib.util.spec_from_file_location("external", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.Ledger(self.path)

    def cli(self, path):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(path), "read"],
            capture_output=True, text=True, check=False,
        )

    def test_before_after_duplicate_and_changed_payload(self):
        ledger = self.ledger()
        self.assertEqual(ledger.read(), {"latest": None, "update_count": 0})
        ledger.apply("op-1")
        expected = {"latest": {"operation_id": "op-1", "release": "42"}, "update_count": 1}
        self.assertEqual(ledger.read(), expected)
        ledger.apply("op-1", release="42")
        self.assertEqual(ledger.read(), expected)
        with self.assertRaises(ValueError):
            ledger.apply("op-1", release="43")
        self.assertEqual(ledger.read(), expected)
        ledger.apply("op-2", release="43")
        self.assertEqual(ledger.read(), {
            "latest": {"operation_id": "op-2", "release": "43"}, "update_count": 2,
        })

    def test_fresh_process_read(self):
        self.ledger().apply("op-1")
        result = self.cli(self.path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "latest": {"operation_id": "op-1", "release": "42"}, "update_count": 1,
        })

    def test_missing_cli_read_does_not_create_file(self):
        self.assertTrue(SCRIPT.is_file(), "receiver fixture is missing")
        result = self.cli(self.path)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.path.exists())

    def test_unrelated_database_rejected_without_modification(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE unrelated (value TEXT)")
            db.execute("INSERT INTO unrelated VALUES ('keep')")
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.ledger()
        result = self.cli(self.path)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.path.read_bytes(), before)

    def test_connections_close_after_success_and_failure(self):
        connections = []
        connect = sqlite3.connect

        def tracked(*args, **kwargs):
            db = connect(*args, **kwargs)
            connections.append(db)
            return db

        with patch.object(sqlite3, "connect", side_effect=tracked):
            ledger = self.ledger()
            ledger.read()
            ledger.apply("op-1")
            with self.assertRaises(ValueError):
                ledger.apply("op-1", "different")
            ledger.read()
            unrelated = self.path.parent / "unrelated.sqlite"
            with closing(connect(unrelated)) as db, db:
                db.execute("CREATE TABLE other (value TEXT)")
            with self.assertRaises(ValueError):
                ledger.open_existing(unrelated)
        self.assertTrue(connections)
        for db in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                db.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
