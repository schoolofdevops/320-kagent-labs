"""Offline checks for the M16 bounded local workload."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[1] / "platform" / "m16" / "run.py"
SETTINGS = {
    "serial": (1, 4, 4),
    "parallel": (4, 4, 4),
    "constrained": (4, 1, 4),
    "limited": (4, 4, 2),
}


class RunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.app = self.root / "app"
        self.app.mkdir()
        if RUNNER.exists():
            shutil.copy(RUNNER, self.app / "run.py")
        (self.app / "report.py").write_text(
            "def summarize(batch): return batch['name']\n"
            "def table(rows): return 'TABLE ' + ','.join(rows)\n"
        )
        self.evidence = self.root / "evidence"
        self.evidence.mkdir()

    def invoke(self):
        return subprocess.run(
            [sys.executable, "-B", str(self.app / "run.py"), str(self.evidence)],
            capture_output=True, text=True, timeout=20,
        )

    def test_batches_have_bounded_attempts_and_matching_receipts(self):
        self.assertTrue(RUNNER.is_file(), "M16 runner is missing")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TABLE serial,parallel,constrained,limited", result.stdout)
        self.assertEqual({p.name for p in self.evidence.iterdir()},
                         {f"{name}.json" for name in SETTINGS} | {"env.json"})
        all_ids = set()
        run_ids = set()
        for name, settings in SETTINGS.items():
            batch = json.loads((self.evidence / f"{name}.json").read_text())
            self.assertEqual(batch["name"], name)
            self.assertEqual(tuple(batch[k] for k in ("clients", "workers", "provider_limit")), settings)
            self.assertEqual(batch["service_ms"], 100)
            self.assertEqual(batch["first_wave"], 4 if name == "limited" else 0)
            self.assertRegex(batch["run_id"], r"^[0-9a-f]{32}$")
            run_ids.add(batch["run_id"])
            self.assertEqual(len(batch["rows"]), 24)
            self.assertEqual(len(batch["receipts"]), 24)
            receipts = {r["id"]: r for r in batch["receipts"]}
            self.assertEqual(len(receipts), 24)
            sequences = [r[key] for r in receipts.values()
                         for key in ("entered_seq", "left_seq")]
            self.assertEqual(sorted(sequences), list(range(48)))
            events = []
            worker_events = []
            provider_events = []
            for row in batch["rows"]:
                self.assertNotIn(row["id"], all_ids)
                all_ids.add(row["id"])
                receipt = receipts[row["id"]]
                self.assertEqual((row["release"], row["status"]), ("42", receipt["status"]))
                self.assertEqual(receipt["release"], "42")
                self.assertLessEqual(batch["start_ns"], row["submitted_ns"])
                self.assertLessEqual(row["submitted_ns"], row["started_ns"])
                self.assertLessEqual(row["started_ns"], receipt["entered_ns"])
                self.assertLessEqual(receipt["entered_ns"], receipt["left_ns"])
                self.assertLess(receipt["entered_seq"], receipt["left_seq"])
                self.assertLessEqual(receipt["left_ns"], row["finished_ns"])
                self.assertLessEqual(row["finished_ns"], batch["end_ns"])
                events += [(row["submitted_ns"], 1), (row["finished_ns"], -1)]
                worker_events += [(row["started_ns"], 1), (row["finished_ns"], -1)]
                if row["status"] == 200:
                    self.assertGreaterEqual(receipt["left_ns"] - receipt["entered_ns"], 100_000_000)
                    provider_events += [(receipt["entered_ns"], 1), (receipt["left_ns"], -1)]
                else:
                    self.assertEqual(row["status"], 429)
            for intervals, maximum in ((events, settings[0]), (worker_events, settings[1]),
                                       (provider_events, settings[2])):
                inflight = 0
                for _, change in sorted(intervals):
                    inflight += change
                    self.assertLessEqual(inflight, maximum)
            statuses = [r["status"] for r in batch["rows"]]
            if name == "limited":
                self.assertIn(429, statuses)
                self.assertIn(200, statuses)
                accepted = [r for r in batch["receipts"] if r["status"] == 200]
                for rejected in (r for r in batch["receipts"] if r["status"] == 429):
                    self.assertEqual(sum(r["entered_seq"] < rejected["entered_seq"] < r["left_seq"]
                                         for r in accepted), settings[2])
            else:
                self.assertEqual(statuses.count(429), 0)
        self.assertEqual(len(run_ids), 1)
        environment = json.loads((self.evidence / "env.json").read_text())
        self.assertEqual(environment["run_id"], next(iter(run_ids)))

    def test_rejects_nonempty_directory_without_modifying_it(self):
        marker = self.evidence / "keep"
        marker.write_text("keep")
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(marker.read_text(), "keep")
        self.assertEqual(list(self.evidence.iterdir()), [marker])

    def test_rejects_symlink_directory(self):
        link = self.root / "link"
        link.symlink_to(self.evidence, target_is_directory=True)
        self.evidence = link
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(link.iterdir()), [])

    def test_rejects_missing_directory(self):
        self.evidence = self.root / "missing"
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.evidence.exists())

    def test_limited_requires_four_clients_and_workers(self):
        self.assertTrue(RUNNER.is_file(), "M16 runner is missing")
        code = (
            "import run\n"
            "for clients, workers in ((3, 4), (4, 3)):\n"
            " try: run.run_batch('limited', clients, workers, 2, 'a' * 32)\n"
            " except ValueError: continue\n"
            " raise AssertionError('invalid limited configuration accepted')\n"
        )
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.app,
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
