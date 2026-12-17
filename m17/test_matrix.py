"""Offline tests for request-correlated M17 evidence."""
import importlib.util
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform" / "m17"
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("matrix", ROOT / "matrix.py")
matrix = importlib.util.module_from_spec(spec)
if (ROOT / "matrix.py").exists():
    spec.loader.exec_module(matrix)


class FakeCluster:
    def __init__(self):
        self.logs = {"checkout": [], "payments": []}

    def __call__(self, command):
        args = command[3:]
        if args[0] == "get":
            team = args[2].removesuffix("-release")
            return json.dumps({"data": {"release": matrix.RELEASES[team]}})
        if args[0] == "logs":
            return "\n".join(json.dumps(x) for x in self.logs[args[1].removesuffix("-tool")])
        team = args[1].removesuffix("-actor")
        dest, target, rid = args[-3:]
        result = {"request_id": rid, "actor": team + "-actor", "destination": dest,
                  "target": target, "egress": "allow" if dest == team + "-tool" else "deny",
                  "tool_result": None}
        if result["egress"] == "allow":
            receipt = {"request_id": rid, "tool": team + "-tool", "target": target,
                       "status": 200 if team == target else 403,
                       "release": matrix.RELEASES[target] if team == target else None}
            result["tool_result"] = receipt
            self.logs[team].append(receipt)
        return json.dumps(result)


class MatrixTests(unittest.TestCase):
    def test_rejects_unmatched_new_tool_receipt(self):
        class Extra(FakeCluster):
            def __call__(self, command):
                output = super().__call__(command)
                if command[3] == "logs" and self.logs["checkout"] and command[4] == "payments-tool":
                    output += '\n{"request_id":"' + "c" * 32 + '"}'
                return output
        with self.assertRaises(ValueError):
            matrix.run_matrix(["kubectl", "-n", "example"], "example", Extra())

    def test_rejects_new_receipt_reusing_baseline_id(self):
        class Reused(FakeCluster):
            def __init__(self):
                super().__init__()
                self.logs["checkout"].append({"request_id": "d" * 32})
            def __call__(self, command):
                output = super().__call__(command)
                if command[3] == "logs" and len(self.logs["checkout"]) > 1 and command[4] == "checkout-tool":
                    output += '\n{"request_id":"' + "d" * 32 + '"}'
                return output
        with self.assertRaises(ValueError):
            matrix.run_matrix(["kubectl", "-n", "example"], "example", Reused())

    def test_rejects_changed_or_lost_log_prefix_and_malformed_new_line(self):
        for variant in ("changed", "lost", "malformed"):
            class Altered(FakeCluster):
                def __init__(self):
                    super().__init__()
                    self.logs["checkout"].append({"request_id": "e" * 32})
                def __call__(self, command):
                    output = super().__call__(command)
                    if command[3] == "logs" and len(self.logs["checkout"]) > 1 and command[4] == "checkout-tool":
                        lines = output.splitlines()
                        if variant == "changed":
                            lines[0] = '{"request_id":"' + "f" * 32 + '"}'
                        elif variant == "lost":
                            lines = lines[1:]
                        else:
                            lines.append("not-json")
                        return "\n".join(lines)
                    return output
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                matrix.run_matrix(["kubectl", "-n", "example"], "example", Altered())

    def test_offline_verification_rejects_unmatched_extra_receipt(self):
        evidence = matrix.run_matrix(["kubectl", "-n", "example"], "example", FakeCluster())
        evidence["tool_logs"]["checkout"].append({"request_id": "f" * 32})
        with self.assertRaises(ValueError):
            matrix.verify(evidence)

    def cli(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["matrix.py", *map(str, args)]), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            result = matrix.main()
        return result, output.getvalue(), errors.getvalue()

    def test_verify_binds_valid_namespace_to_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp)
            namespace = "m17-0123456789abcdef"
            evidence = matrix.run_matrix(["kubectl", "-n", "example"], namespace, FakeCluster())
            (path / "matrix.json").write_text(json.dumps(evidence))
            for journal, expected in [({"namespace": namespace}, 0),
                                      ({"namespace": "m17-fedcba9876543210"}, 1),
                                      ({"namespace": "invalid"}, 1), ({}, 1)]:
                (path / "journal.json").write_text(json.dumps(journal))
                result, _, _ = self.cli(path, "--verify")
                self.assertEqual(result, expected)
            (path / "journal.json").unlink()
            self.assertEqual(self.cli(path, "--verify")[0], 1)

    def test_live_refuses_existing_file_before_connect(self):
        import cluster
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp)
            (path / "matrix.json").write_text("original")
            with patch.object(cluster, "connect") as connect:
                result, _, _ = self.cli(path, "--anchor", path / "target.json")
            self.assertEqual(result, 1)
            connect.assert_not_called()
            self.assertEqual((path / "matrix.json").read_text(), "original")

    def test_live_exclusive_write_prevents_race(self):
        import cluster
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp)
            def race(*args):
                (path / "matrix.json").write_text("other run")
                return {}
            with patch.object(cluster, "connect", return_value=([], "m17-0123456789abcdef")), \
                    patch.object(matrix, "run_matrix", side_effect=race):
                result, _, _ = self.cli(path, "--anchor", path / "target.json")
            self.assertEqual(result, 1)
            self.assertEqual((path / "matrix.json").read_text(), "other run")

    def test_command_timeout_is_concise(self):
        with patch.object(matrix.subprocess, "run",
                          side_effect=subprocess.TimeoutExpired(["sensitive"], 1)) as run:
            with self.assertRaisesRegex(ValueError, "timed out"):
                matrix.command(["kubectl"])
            self.assertGreater(run.call_args.kwargs["timeout"], 0)

    def test_denied_actor_result_must_be_explicit_null(self):
        evidence = matrix.run_matrix(["kubectl", "-n", "example"], "example", FakeCluster())
        del evidence["cases"][0]["actor_result"]
        with self.assertRaises(ValueError):
            matrix.verify(evidence)

    def test_correlated_matrix_and_tamper_detection(self):
        self.assertTrue(callable(getattr(matrix, "run_matrix", None)), "matrix runner missing")
        evidence = matrix.run_matrix(["kubectl", "-n", "example"], "example", FakeCluster())
        self.assertEqual(len(evidence["cases"]), 9)
        matrix.verify(evidence)
        evidence["cases"][1]["request_id"] = evidence["cases"][0]["request_id"]
        with self.assertRaises(ValueError):
            matrix.verify(evidence)

    def test_mismatched_tool_log_is_rejected(self):
        self.assertTrue(callable(getattr(matrix, "run_matrix", None)), "matrix runner missing")
        class BadCluster(FakeCluster):
            def __call__(self, command):
                output = super().__call__(command)
                if command[3] == "logs" and output:
                    lines = output.splitlines()
                    record = json.loads(lines[0])
                    record["status"] = 403
                    lines[0] = json.dumps(record)
                    return "\n".join(lines)
                return output
        with self.assertRaises(ValueError):
            matrix.run_matrix(["kubectl", "-n", "example"], "example", BadCluster())

    def test_unavailable_release_is_rejected(self):
        self.assertTrue(callable(getattr(matrix, "run_matrix", None)), "matrix runner missing")
        class Missing(FakeCluster):
            def __call__(self, command):
                if command[3] == "get":
                    return "{}"
                return super().__call__(command)
        with self.assertRaises(ValueError):
            matrix.run_matrix(["kubectl", "-n", "example"], "example", Missing())

    def test_historical_ids_and_denied_receipts_are_rejected(self):
        self.assertTrue(callable(getattr(matrix, "run_matrix", None)), "matrix runner missing")
        from unittest.mock import patch
        fake = FakeCluster()
        fake.logs["checkout"].append({"request_id": "a" * 32})
        with patch.object(matrix.secrets, "token_hex", side_effect=lambda n: "a" * (n * 2)):
            with self.assertRaises(ValueError):
                matrix.run_matrix(["kubectl", "-n", "example"], "example", fake)
        evidence = matrix.run_matrix(["kubectl", "-n", "example"], "example", FakeCluster())
        evidence["tool_logs"]["checkout"].append({"request_id": evidence["cases"][0]["request_id"]})
        with self.assertRaises(ValueError):
            matrix.verify(evidence)

    def test_unrelated_historical_logs_not_saved(self):
        self.assertTrue(callable(getattr(matrix, "run_matrix", None)), "matrix runner missing")
        fake = FakeCluster()
        fake.logs["checkout"].append({"request_id": "b" * 32, "private": "do not persist"})
        evidence = matrix.run_matrix(["kubectl", "-n", "example"], "example", fake)
        self.assertNotIn("do not persist", json.dumps(evidence))


if __name__ == "__main__":
    unittest.main()
