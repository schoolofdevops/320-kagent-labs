import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "platform" / "m13" / "managed"
sys.path.insert(0, str(ROOT))


class RecoveryTest(unittest.TestCase):
    def test_journal_persists_creation_intent_before_confirmation(self):
        from journal import Journal
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(Path(directory) / "journal.json")
            journal.write({"objects": [], "sessions": [], "pending": None})
            journal.intent("object", {"kind": "Agent", "name": "example"})
            self.assertEqual(json.loads(journal.path.read_text())["pending"],
                             {"type": "object", "kind": "Agent", "name": "example"})
            journal.confirm({"kind": "Agent", "name": "example", "uid": "uid"})
            data = json.loads(journal.path.read_text())
            self.assertIsNone(data["pending"])
            self.assertEqual(data["objects"][0]["uid"], "uid")

    def test_unknown_creation_fails_closed(self):
        from recover import cleanup
        with tempfile.TemporaryDirectory() as directory:
            from journal import Journal
            journal = Journal(Path(directory) / "journal.json")
            journal.write({"objects": [], "sessions": [], "pending": {"type": "object"}})
            with self.assertRaisesRegex(ValueError, "unknown"):
                cleanup(journal, FakeBackend())

    def test_object_confirmation_requires_uid(self):
        from journal import Journal
        with tempfile.TemporaryDirectory() as directory:
            journal = Journal(Path(directory) / "journal.json")
            journal.write({"objects": [], "sessions": [], "pending": None})
            journal.intent("object", {"kind": "Agent", "name": "example"})
            with self.assertRaisesRegex(ValueError, "identity"):
                journal.confirm({"kind": "Agent", "name": "example"})
            self.assertIsNotNone(journal.read()["pending"])

    def test_interrupted_session_delete_and_agent_cleanup_resume(self):
        from recover import cleanup
        from journal import Journal
        for interrupted in ("s1", "s2"):
            with self.subTest(interrupted=interrupted), tempfile.TemporaryDirectory() as directory:
                journal = Journal(Path(directory) / "journal.json")
                journal.write({"pending": None, "sessions": [{"id": "s1"}, {"id": "s2"}],
                               "objects": [{"kind": "ConfigMap", "name": "b", "uid": "v"},
                                           {"kind": "Agent", "name": "a", "uid": "u"}]})
                backend = FakeBackend()
                backend.interrupt = interrupted
                with self.assertRaises(RuntimeError):
                    cleanup(journal, backend)
                self.assertFalse(backend.deleted_objects)
                backend.interrupt = "a"
                with self.assertRaises(RuntimeError):
                    cleanup(journal, backend)
                self.assertEqual(set(backend.sessions), set())
                cleanup(journal, backend)
                cleanup(journal, backend)
                self.assertEqual(set(backend.deleted_objects), {"a", "b"})


class FakeBackend:
    def __init__(self):
        self.sessions = {"s1", "s2"}
        self.objects = {"a", "b"}
        self.deleted_objects = []
        self.interrupt = None

    def session_absent(self, session):
        return session["id"] not in self.sessions

    def delete_session(self, session):
        self.sessions.remove(session["id"])
        if self.interrupt == session["id"]:
            self.interrupt = None
            raise RuntimeError("interrupted")

    def delete_object(self, item):
        if item["name"] in self.objects:
            self.objects.remove(item["name"])
            self.deleted_objects.append(item["name"])
        if self.interrupt == item["name"]:
            self.interrupt = None
            raise RuntimeError("interrupted")


if __name__ == "__main__":
    unittest.main()
