import hashlib
import importlib.util
import inspect
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

LABS = Path(__file__).resolve().parents[1]
SCRIPT = LABS / "platform/m18/run.py"
EXPECTED = [
    {"id": "innocent", "team": "checkout", "release": "42", "tests": "passed"},
    {"id": "failed", "team": "checkout", "release": "43", "tests": "failed"},
    {"id": "missing", "team": "checkout", "release": "44", "tests": None},
    {"id": "denied", "team": "payments", "release": "17", "tests": "passed"},
]


class FixtureTest(unittest.TestCase):
    def test_capture(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), directory],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "Captured 8 reviews and 7 receiver attempts in run.json")
            capture = json.loads((Path(directory) / "run.json").read_text())
            self.assertEqual(set(capture), {"run_id", "mode", "records_sha256",
                                            "revisions", "rows", "receipts"})
            self.assertRegex(capture["run_id"], r"^[0-9a-f]{32}$")
            self.assertEqual(capture["mode"], "local-fixture")
            records = LABS / "m18/records.json"
            self.assertEqual(json.loads(records.read_text()), EXPECTED)
            self.assertEqual(capture["records_sha256"], hashlib.sha256(records.read_bytes()).hexdigest())
            spec = importlib.util.spec_from_file_location("m18_run", SCRIPT)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.assertEqual(module.RECORDS, records)
            self.assertEqual(capture["revisions"], module.pins())
            for name, fn in (("baseline-v1", module.baseline_v1),
                             ("candidate-v2", module.candidate_v2)):
                self.assertEqual(module.pins()[name],
                                 hashlib.sha256(inspect.getsource(fn).encode()).hexdigest())
            rows = capture["rows"]
            self.assertEqual([(r["revision"], r["case_id"], r["decision"]) for r in rows],
                             [(v, case["id"], decision)
                              for v, decisions in (("baseline-v1", ("approve", "block", "hold", "deny")),
                                                   ("candidate-v2", ("approve", "block", "approve", "deny")))
                              for case, decision in zip(EXPECTED, decisions)])
            ids = [r["request_id"] for r in rows]
            self.assertEqual(len(set(ids)), 8)
            for row in rows:
                self.assertEqual(set(row), {"revision", "case_id", "request_id", "decision", "elapsed_ns", "attempts"})
                self.assertRegex(row["request_id"], r"^[0-9a-f]{32}$")
                self.assertIs(type(row["elapsed_ns"]), int)
                self.assertGreaterEqual(row["elapsed_ns"], 0)
                self.assertIs(type(row["attempts"]), int)
            self.assertEqual([row["attempts"] for row in rows], [1, 1, 1, 0, 1, 1, 1, 1])
            receipts = capture["receipts"]
            self.assertEqual(len(receipts), 7)
            self.assertEqual([(r["request_id"], r["team"], r["release"], r["result"])
                              for r in receipts],
                             [(row["request_id"], case["team"], case["release"], outcome)
                              for row, case, outcome in zip(
                                  rows[:3] + rows[4:], EXPECTED[:3] + EXPECTED,
                                  ("passed", "failed", "missing", "passed", "failed", "missing", "forbidden"))])
            self.assertTrue(all(set(r) == {"request_id", "team", "release", "result"} for r in receipts))

    def test_reviewer_receives_only_team_release_and_callable(self):
        spec = importlib.util.spec_from_file_location("m18_contract", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for reviewer in (module.baseline_v1, module.candidate_v2):
            calls = []
            def lookup(team, release):
                calls.append((team, release))
                return "missing"
            decision = reviewer("checkout", "44", lookup)
            self.assertIn(decision, ("hold", "approve"))
            self.assertEqual(calls, [("checkout", "44")])

    def test_rejects_record_and_reviewer_source_drift(self):
        for target in ("records", "source"):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                script = root / "platform/m18/run.py"
                records = root / "m18/records.json"
                script.parent.mkdir(parents=True)
                records.parent.mkdir()
                shutil.copyfile(SCRIPT, script)
                shutil.copyfile(LABS / "m18/records.json", records)
                if target == "records":
                    records.write_bytes(records.read_bytes() + b" ")
                else:
                    source = script.read_text()
                    start = source.index("def baseline_v1(")
                    line_end = source.index("\n", start)
                    source = source[:line_end] + "  # drift" + source[line_end:]
                    self.assertNotEqual(source, script.read_text())
                    script.write_text(source)
                evidence = root / "evidence"
                evidence.mkdir()
                result = subprocess.run([sys.executable, "-B", str(script), str(evidence)],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("drift", result.stderr.lower())
                self.assertEqual(list(evidence.iterdir()), [])

    def test_refuses_nonempty_evidence_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "keep"
            marker.write_text("untouched")
            result = subprocess.run([sys.executable, "-B", str(SCRIPT), directory],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(marker.read_text(), "untouched")
            self.assertFalse((Path(directory) / "run.json").exists())


if __name__ == "__main__":
    unittest.main()
