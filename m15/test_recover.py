import importlib.util
import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "platform/m15"
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("m15_recover", ROOT / "recover.py")
recover = importlib.util.module_from_spec(spec)
if (ROOT / "recover.py").exists():
    spec.loader.exec_module(recover)


class RecoveryTests(unittest.TestCase):
    def test_default_port_is_18115(self):
        captured = []
        parse = argparse.ArgumentParser.parse_args
        def parse_args(parser, *args, **kwargs):
            result = parse(parser, *args, **kwargs)
            captured.append(result.port)
            return result
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "journal.json").write_text('{"target": {}}')
            with patch.object(sys, "argv", ["recover.py", "/unused", tmp, "--anchor", "/unused"]), \
                 patch.object(argparse.ArgumentParser, "parse_args", parse_args), \
                 patch.object(recover, "load_state", side_effect=ValueError("stop")):
                with self.assertRaisesRegex(ValueError, "stop"):
                    recover.main()
        self.assertEqual(captured, [18115])

    def test_pending_intent_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            target = {"run": "m15-0123456789abcdef"}
            (out / "journal.json").write_text(json.dumps({"target": target, "pending": {"type": "object"}}))
            with self.assertRaises(ValueError):
                recover.load_state(out, target)

    def test_changed_uid_never_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            name = "m15-0123456789abcdef"
            target = {"run": name, "user": name + "@example.invalid",
                      "context": "kind-agenthub-test", "clusterUID": "uid", "anchor": "/anchor"}
            state = {"target": target, "pending": None, "sessions": [],
                     "objects": [{"kind": "Harness", "name": name, "uid": "old"}]}
            (out / "journal.json").write_text(json.dumps(state))
            obj = {"metadata": {"name": name, "namespace": "kagent", "uid": "new",
                                 "labels": {"m15-run": name}}}
            with patch.object(recover.runtime, "command", return_value=json.dumps(obj)) as command:
                with self.assertRaises(ValueError):
                    recover.cleanup(out, [], 18106, target)
            self.assertFalse(any("delete" in c.args[0] for c in command.call_args_list))
            self.assertEqual(json.loads((out / "journal.json").read_text()), state)
