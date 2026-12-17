import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform/m14"))
import resume_boundary

SOURCE = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
HEAD = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
CP = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
FORK = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
REQ = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
FREQ = "ffffffff-ffff-4fff-8fff-ffffffffffff"
AGENT = {"ref": {"name": "agent", "namespace": "kagent"}, "uid": "agent-uid"}
TAG = {"name": "checkpoint-" + CP, "atespace": "kagent", "uid": "tag-uid"}


class Runtime:
    port, user = 1234, "owner"
    base = ["kubectl", "--kubeconfig", "/private/config", "--context", "isolated"]

    def __init__(self, out):
        self.out = Path(out)
        self.sessions = {SOURCE: {"id": SOURCE, "agent": AGENT}, FORK: {"id": FORK, "agent": AGENT}}
        self.deletions = []
        self.pending = None

    def delete_session(self, sid):
        self.deletions.append(sid)
        self.sessions.pop(sid)


class Client:
    def __init__(self):
        self.exists = True
        self.visible = []
        self.deletes = []

    def list_checkpoints(self, source):
        return [self.get_checkpoint(CP)] if self.exists else []

    def get_checkpoint(self, cp):
        return {"id": CP, "session_id": SOURCE, "head_task_id": HEAD,
                "name": "generated", "state": "CHECKPOINT_STATE_READY"}

    def delete_checkpoint(self, cp):
        self.deletes.append(cp)
        self.exists = False
        return {"checkpoint_id": cp}

    def _call(self, name, args):
        if name != "list_sessions":
            raise AssertionError(name)
        return {"sessions": self.visible}


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.rt = Runtime(self.tmp.name)
        self.client = Client()
        self.active = {"session_id": SOURCE, "head_task_id": HEAD, "create_request_id": REQ,
                       "phase": "new", "forks": []}
        self.journal = dict(self.active, phase="ready", checkpoint_id=CP, name="generated",
                            tag=TAG, forks=[{"id": FORK, "request_id": FREQ, "phase": "adopted"}])
        self.write()

    def write(self):
        (self.rt.out / "checkpoint-active.json").write_text(json.dumps(self.active))
        (self.rt.out / "checkpoint.json").write_text(json.dumps(self.journal))

    def tags(self, base):
        return [{"metadata": TAG}] if self.client.exists else []

    def resume(self):
        with patch.object(resume_boundary.control, "Client", return_value=self.client), \
             patch.object(resume_boundary.boundary, "list_tags", side_effect=self.tags):
            return resume_boundary.resume(self.rt)

    def test_adopted_fork_is_removed_before_checkpoint_and_idempotent(self):
        self.resume()
        self.assertEqual(self.rt.deletions, [FORK])
        self.assertEqual(self.client.deletes, [CP])
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())
        self.resume()
        self.assertEqual(self.client.deletes, [CP])

    def test_already_popped_fork_requires_confirmed_absence(self):
        self.rt.sessions.pop(FORK)
        self.resume()
        self.assertEqual(self.rt.deletions, [])
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())

    def test_after_checkpoint_deletion(self):
        self.rt.sessions.pop(FORK)
        self.journal["forks"][0]["phase"] = "deleted"
        self.journal["phase"] = "checkpoint_deleted"
        self.client.exists = False
        self.write()
        self.resume()
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())
        self.assertEqual(self.client.deletes, [])

    def test_cleaned_before_guard_unlink(self):
        self.rt.sessions.pop(FORK)
        self.journal["forks"][0]["phase"] = "deleted"
        self.journal["phase"] = "cleaned"
        self.client.exists = False
        self.write()
        self.resume()
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())

    def test_refuses_unknown_or_mismatched_identity(self):
        for change in ("request", "head", "source", "fork", "tag"):
            with self.subTest(change=change):
                old_active = self.active.copy()
                old_journal = json.loads(json.dumps(self.journal))
                old_sessions = self.rt.sessions.copy()
                if change == "request":
                    self.active["create_request_id"] = FREQ
                elif change == "head":
                    self.journal["head_task_id"] = FREQ
                elif change == "source":
                    self.rt.sessions.pop(SOURCE)
                elif change == "fork":
                    self.journal["forks"][0]["phase"] = "requested"
                else:
                    self.journal["tag"]["uid"] = "changed"
                self.write()
                with self.assertRaises(Exception):
                    self.resume()
                self.assertTrue((self.rt.out / "checkpoint-active.json").exists())
                self.assertEqual(self.client.deletes, [])
                self.active, self.journal, self.rt.sessions = old_active, old_journal, old_sessions

    def test_popped_fork_still_visible_refuses(self):
        self.rt.sessions.pop(FORK)
        self.client.visible = [{"id": FORK}]
        with self.assertRaises(Exception):
            self.resume()
        self.assertEqual(self.client.deletes, [])

    def test_inconclusive_checkpoint_list_retains_guard(self):
        def fail(source):
            raise OSError("unavailable")
        self.client.list_checkpoints = fail
        with self.assertRaises(OSError):
            self.resume()
        self.assertTrue((self.rt.out / "checkpoint-active.json").exists())

    def test_delete_response_lost_then_resume(self):
        self.rt.sessions.pop(FORK)
        self.journal["forks"][0]["phase"] = "deleted"
        self.journal["phase"] = "delete_requested"
        self.client.exists = False
        self.write()
        self.resume()
        self.assertEqual(self.client.deletes, [])
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())

    def test_popped_fork_paginated_inventory_fails_closed(self):
        self.rt.sessions.pop(FORK)
        self.client._call = lambda name, args: {"sessions": [], "next_page_token": "more"}
        with self.assertRaisesRegex(ValueError, "inconclusive"):
            self.resume()
        self.assertEqual(self.client.deletes, [])

    def test_checkpoint_head_changed_refuses_mutation(self):
        original = self.client.get_checkpoint
        self.client.get_checkpoint = lambda cp: dict(original(cp), head_task_id=FREQ)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.resume()
        self.assertEqual(self.rt.deletions, [])
        self.assertEqual(self.client.deletes, [])

    def test_received_owned_fork_is_recorded_adopted_before_delete(self):
        self.journal["forks"][0]["phase"] = "received"
        self.write()
        def interrupted(sid):
            record = json.loads((self.rt.out / "checkpoint.json").read_text())
            self.assertEqual(record["forks"][0]["phase"], "adopted")
            raise RuntimeError("interrupted")
        self.rt.delete_session = interrupted
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            self.resume()
        self.assertTrue((self.rt.out / "checkpoint-active.json").exists())
        self.rt.delete_session = lambda sid: self.rt.sessions.pop(sid)
        self.resume()
        self.assertFalse((self.rt.out / "checkpoint-active.json").exists())

    def test_received_fork_requires_owned_matching_identity_and_no_pending(self):
        for mode in ("missing", "agent", "pending"):
            with self.subTest(mode=mode):
                self.journal["forks"][0]["phase"] = "received"
                self.rt.sessions[FORK] = {"id": FORK, "agent": AGENT}
                self.rt.pending = None
                if mode == "missing":
                    self.rt.sessions.pop(FORK)
                elif mode == "agent":
                    self.rt.sessions[FORK] = {"id": FORK, "agent": {"ref": AGENT["ref"], "uid": "other"}}
                else:
                    self.rt.pending = {"type": "session"}
                self.write()
                with self.assertRaises(Exception):
                    self.resume()
                self.assertEqual(self.rt.deletions, [])
                self.assertEqual(self.client.deletes, [])
                self.assertTrue((self.rt.out / "checkpoint-active.json").exists())

    def test_received_fork_requires_matching_active_checkpoint(self):
        self.journal["forks"][0]["phase"] = "received"
        self.journal["phase"] = "delete_requested"
        self.client.exists = False
        self.write()
        with self.assertRaisesRegex(ValueError, "active checkpoint"):
            self.resume()
        self.assertEqual(self.rt.deletions, [])
        self.assertTrue((self.rt.out / "checkpoint-active.json").exists())


if __name__ == "__main__":
    unittest.main()
