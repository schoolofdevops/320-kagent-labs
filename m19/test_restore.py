import contextlib
import importlib.util
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "platform/m19/restore.py"


class RestoreDrillTest(unittest.TestCase):
    def test_staged_upgrade_and_separate_restore(self):
        self.assertTrue(SCRIPT.exists(), "restore drill script is missing")
        spec = importlib.util.spec_from_file_location("restore_drill", SCRIPT)
        drill = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(drill)
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()) as output:
            root = Path(temp)
            drill.run(root)
            self.assertIn("v2 before migration: rejected", output.getvalue())
            self.assertIn("v2 after migration: accepted", output.getvalue())
            self.assertIn("post-backup task and file: absent", output.getvalue())
            with sqlite3.connect(root / "restored/tasks.db") as db:
                self.assertEqual(db.execute("SELECT id, title FROM tasks ORDER BY id").fetchall(),
                                 [(1, "review release"), (2, "check policy")])
            self.assertEqual((root / "restored/workspace/notes.txt").read_bytes(), b"original workspace\n")
            self.assertFalse((root / "restored/workspace/later.txt").exists())
            with sqlite3.connect(root / "live/tasks.db") as db:
                self.assertEqual(db.execute("SELECT id FROM tasks ORDER BY id").fetchall(), [(1,), (2,), (3,)])
            self.assertTrue((root / "live/workspace/later.txt").exists())


if __name__ == "__main__":
    unittest.main()
