import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPORT = Path(__file__).resolve().parents[1] / "platform/m16/report.py"


def sequence(receipts):
    events = sorted((r[field], 0 if field == "left_ns" else 1, i, field)
                    for i, r in enumerate(receipts)
                    for field in ("entered_ns", "left_ns"))
    for seq, (_, _, i, field) in enumerate(events):
        receipts[i][field.replace("_ns", "_seq")] = seq


def load_report():
    spec = importlib.util.spec_from_file_location("m16_report", REPORT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def batch(name="serial", clients=1, workers=4, limit=4):
    rows, receipts = [], []
    for i in range(24):
        start = i * 100_000_000 + 1
        ident = f"{'a' * 32}-{name}-{i:02d}"
        rows.append(dict(id=ident, release="42", submitted_ns=start,
                         started_ns=start, finished_ns=start + 100_000_000,
                         status=200))
        receipts.append(dict(id=ident, release="42", status=200,
                             entered_ns=start, left_ns=start + 100_000_000))
    result = dict(name=name, run_id="a" * 32, clients=clients, workers=workers,
                  provider_limit=limit, service_ms=100, start_ns=0,
                  end_ns=2_400_000_002, rows=rows, receipts=receipts,
                  first_wave=4 if name == "limited" else 0)
    if name == "limited":
        for i in range(4):
            row, receipt = rows[i], receipts[i]
            start = i + 1
            end = start + (100_000_000 if i < 2 else 1_000_000)
            row.update(submitted_ns=start, started_ns=start, finished_ns=end,
                       status=200 if i < 2 else 429)
            receipt.update(entered_ns=start, left_ns=end, status=row["status"])
    sequence(receipts)
    return result


def environment():
    return dict(run_id="a" * 32, tasks_per_batch=24, service_ms=100,
                python="3.13", os="test OS", cpu="test CPU", cpu_count=4,
                monotonic_resolution_seconds=1e-9)


class ReportTests(unittest.TestCase):
    def test_summary_metrics_and_table(self):
        report = load_report()
        summary = report.summarize(batch())
        self.assertEqual(summary["attempted"], 24)
        self.assertEqual(summary["completed"], 24)
        self.assertEqual(summary["errors"], 0)
        self.assertEqual(summary["peak_outstanding"], 1)
        self.assertEqual(summary["peak_workers"], 1)
        self.assertEqual(summary["p95_end_to_end_ms"], 100)
        self.assertEqual(summary["p95_success_ms"], 100)
        self.assertEqual(summary["p95_queue_ms"], 0)
        self.assertEqual(summary["p95_execution_ms"], 100)
        self.assertAlmostEqual(summary["throughput_per_s"], 24 / 2.400000002)
        self.assertIn("serial", report.table([summary]))

    def test_rejects_tampering(self):
        report = load_report()
        for mutate in (
            lambda b: b["receipts"].pop(),
            lambda b: b["receipts"][0].update(id="other"),
            lambda b: b["receipts"][0].update(status=429),
            lambda b: b["rows"][0].update(finished_ns=-1),
            lambda b: b["rows"][1].update(submitted_ns=1),
            lambda b: b["receipts"][0].update(left_ns=2),
            lambda b: b["rows"][0].update(release="43"),
            lambda b: b.update(service_ms=99),
        ):
            evidence = batch()
            mutate(evidence)
            with self.subTest(mutation=mutate), self.assertRaises(ValueError):
                report.summarize(evidence)

    def test_limited_errors_and_constrained_queue_are_separate(self):
        report = load_report()
        limited = batch("limited", 4, 4, 2)
        summary = report.summarize(limited)
        self.assertEqual((summary["completed"], summary["errors"]), (22, 2))
        self.assertEqual(summary["peak_workers"], 4)
        self.assertEqual(summary["peak_provider"], 2)
        self.assertEqual(summary["p95_success_ms"], 100)
        self.assertAlmostEqual(summary["throughput_per_s"], 22 / 2.400000002)

        constrained = batch("constrained", 4, 1, 4)
        for row in constrained["rows"]:
            row["submitted_ns"] -= min(row["submitted_ns"], 10_000_000)
        summary = report.summarize(constrained)
        self.assertEqual(summary["peak_workers"], 1)
        self.assertEqual(summary["p95_queue_ms"], 10)
        self.assertEqual(summary["p95_end_to_end_ms"], 110)
        self.assertEqual(summary["errors"], 0)

    def test_rejects_consistently_stale_ids_and_unsupported_rejections(self):
        report = load_report()
        evidence = batch()
        evidence["rows"][0]["id"] = evidence["receipts"][0]["id"] = "stale"
        with self.assertRaises(ValueError):
            report.summarize(evidence)
        evidence = batch("limited", 4, 4, 2)
        row, receipt = evidence["rows"][2], evidence["receipts"][2]
        row.update(submitted_ns=250_000_000, started_ns=250_000_000,
                   finished_ns=251_000_000)
        receipt.update(entered_ns=250_000_000, left_ns=251_000_000)
        with self.assertRaises(ValueError):
            report.summarize(evidence)
        evidence = batch("limited", 4, 4, 2)
        for i in (2, 3):
            evidence["rows"][i]["status"] = evidence["receipts"][i]["status"] = 200
        with self.assertRaises(ValueError):
            report.summarize(evidence)

    def test_table_includes_provider_peak(self):
        report = load_report()
        self.assertIn("provider", report.table([report.summarize(batch())]).lower())

    def test_tied_rejection_needs_actual_saturated_event_order(self):
        report = load_report()
        evidence = batch("limited", 4, 4, 2)
        row, receipt = evidence["rows"][4], evidence["receipts"][4]
        instant = evidence["receipts"][0]["left_ns"]
        row.update(submitted_ns=instant, started_ns=instant, finished_ns=instant + 1, status=429)
        receipt.update(entered_ns=instant, left_ns=instant + 1, status=429)
        sequence(evidence["receipts"])
        with self.assertRaises(ValueError):
            report.summarize(evidence)
        first = evidence["receipts"][0]
        first["left_seq"], receipt["entered_seq"] = receipt["entered_seq"], first["left_seq"]
        self.assertEqual(report.summarize(evidence)["errors"], 3)

    def test_adjacent_admissions_do_not_make_provider_saturated(self):
        report = load_report()
        evidence = batch("limited", 4, 4, 2)
        boundary = 100_000_001
        for i, (start, end) in enumerate(((1, boundary), (boundary, 200_000_001),
                                           (boundary, boundary + 1), (boundary, boundary + 1))):
            evidence["rows"][i].update(submitted_ns=start, started_ns=start, finished_ns=end)
            evidence["receipts"][i].update(entered_ns=start, left_ns=end)
        sequence(evidence["receipts"])
        with self.assertRaisesRegex(ValueError, "429 without provider saturation"):
            report.summarize(evidence)

    def test_rejects_first_wave_id_moved_to_last_entry(self):
        report = load_report()
        evidence = batch("limited", 4, 4, 2)
        for group in ("rows", "receipts"):
            first, last = evidence[group][0], evidence[group][23]
            first["id"], last["id"] = last["id"], first["id"]
        with self.assertRaisesRegex(ValueError, "first.wave"):
            report.summarize(evidence)

    def test_rejects_fifth_client_entering_before_first_departure(self):
        report = load_report()
        evidence = batch("limited", 4, 4, 2)
        row, receipt = evidence["rows"][4], evidence["receipts"][4]
        row.update(submitted_ns=4, started_ns=4, finished_ns=1_000_004, status=429)
        receipt.update(entered_ns=4, left_ns=1_000_004, status=429)
        evidence["rows"][2]["finished_ns"] = 4
        evidence["receipts"][2]["left_ns"] = 4
        sequence(evidence["receipts"])
        evidence["receipts"][2]["left_seq"] = 5
        receipt["entered_seq"] = 3
        evidence["receipts"][3]["entered_seq"] = 4
        with self.assertRaisesRegex(ValueError, "first.wave"):
            report.summarize(evidence)

    def test_rejects_bad_event_sequences_and_first_wave(self):
        report = load_report()
        for mutate in (
            lambda b: b["receipts"][0].update(entered_seq=1),
            lambda b: b["receipts"][0].update(entered_seq=48),
            lambda b: b["receipts"][0].update(entered_seq=True),
            lambda b: b["receipts"][0].pop("left_seq"),
            lambda b: b["receipts"][0].update(entered_seq=1, left_seq=0),
            lambda b: b.update(first_wave=4),
        ):
            evidence = batch()
            mutate(evidence)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                report.summarize(evidence)
        evidence = batch()
        a, b = evidence["receipts"][0], evidence["receipts"][1]
        a["entered_seq"], b["entered_seq"] = b["entered_seq"], a["entered_seq"]
        with self.assertRaises(ValueError):
            report.summarize(evidence)
        evidence = batch("limited", 4, 4, 2)
        evidence["first_wave"] = 0
        with self.assertRaises(ValueError):
            report.summarize(evidence)

    def test_environment_validation(self):
        report = load_report()
        report.validate_environment(environment(), "a" * 32)
        for field, value in (("run_id", "b" * 32), ("tasks_per_batch", 23),
                             ("service_ms", 99), ("python", ""), ("os", " "),
                             ("cpu", None), ("cpu_count", 0),
                             ("cpu_count", True), ("monotonic_resolution_seconds", 0),
                             ("monotonic_resolution_seconds", float("nan"))):
            env = environment()
            env[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                report.validate_environment(env, "a" * 32)

    def test_cli_validates_set_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "env.json").write_text(json.dumps(environment()))
            for name, c, w, p in (("serial", 1, 4, 4), ("parallel", 4, 4, 4),
                                   ("constrained", 4, 1, 4), ("limited", 4, 4, 2)):
                (root / f"{name}.json").write_text(json.dumps(batch(name, c, w, p)))
            result = subprocess.run([sys.executable, "-B", str(REPORT), str(root)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("constrained", result.stdout)
            self.assertIn("synchronized", result.stdout)
            bad_env = environment()
            bad_env["run_id"] = "b" * 32
            (root / "env.json").write_text(json.dumps(bad_env))
            result = subprocess.run([sys.executable, "-B", str(REPORT), str(root)],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("env.json run_id", result.stderr)
            (root / "env.json").write_text(json.dumps(environment()))
            bad = batch("limited", 4, 4, 2)
            bad["run_id"] = "b" * 32
            (root / "limited.json").write_text(json.dumps(bad))
            result = subprocess.run([sys.executable, "-B", str(REPORT), str(root)],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("run_id", result.stderr)


if __name__ == "__main__":
    unittest.main()
