import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2] / "platform" / "m13" / "managed"
sys.path.insert(0, str(ROOT))
import recover
from journal import Journal
from resources import resources

RUN = "m13-0123456789abcdef"
TARGET = {"run": RUN, "user": RUN + "@example.invalid",
          "context": "kind-test", "clusterUID": "cluster", "anchor": "/anchor"}


class BackendTest(unittest.TestCase):
    def test_cleanup_rejects_nonprefix_before_deletion(self):
        with tempfile.TemporaryDirectory() as d:
            journal = Journal(Path(d) / "journal.json")
            obj = resources(RUN)[1]
            journal.write({"target": TARGET, "pending": None, "sessions": [],
                           "objects": [{"kind": obj["kind"], "name": obj["metadata"]["name"], "uid": "u"}]})
            backend = recover.Backend(["kubectl"], ["kagent"], Path(d), TARGET)
            with patch.object(recover, "command") as command:
                with self.assertRaises(ValueError):
                    recover.cleanup(journal, backend)
                command.assert_not_called()

    def test_object_deletion_uses_uid_precondition(self):
        with tempfile.TemporaryDirectory() as d:
            backend = recover.Backend(["kubectl"], ["kagent"], Path(d), TARGET)
            item = {"kind": "ConfigMap", "name": RUN + "-fixture", "uid": "uid"}
            obj = {"metadata": {"name": item["name"], "uid": "uid", "namespace": "kagent",
                                "labels": {"m13-run": RUN}}}
            with patch.object(recover, "command", side_effect=[json.dumps(obj), "", ""]) as cmd:
                backend.delete_object(item)
                self.assertEqual(json.loads(cmd.call_args_list[1].args[1])["preconditions"], {"uid": "uid"})

    def test_ambiguous_not_found_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            backend = recover.Backend(["kubectl"], ["kagent"], Path(d), TARGET)
            result = type("Result", (), {"returncode": 1, "stderr": "network NotFound", "stdout": ""})()
            with patch.object(recover.subprocess, "run", return_value=result):
                with self.assertRaises(ValueError):
                    backend.session_absent({"id": "id", "agent": {}})
