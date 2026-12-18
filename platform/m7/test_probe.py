import json
import subprocess
import unittest
from pathlib import Path

PROBE = Path(__file__).with_name("probe.py")


class ProbeTest(unittest.TestCase):
    def test_mixed_worker_logs_select_only_m7_error(self):
        records = ["not json", json.dumps({"time": "2026-12-17T14:01:00Z", "req": {"actor_template_name": "other"},
                                           "err": "wakeup probe other"}),
                   json.dumps({"time": "2026-12-17T14:01:00Z", "req": {"actor_template_name": "m7-readiness-123"},
                               "err": "wakeup probe 8081/readyz: connection refused"})]
        p = subprocess.run(["python3", str(PROBE), "m7-readiness-123", "2026-12-17T14:00:00Z"], input="\n".join(records), text=True,
                           capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("8081/readyz", json.loads(p.stdout)["err"])
        self.assertEqual(json.loads(p.stdout)["template"], "m7-readiness-123")

    def test_previous_template_and_old_timestamp_are_rejected(self):
        for template, when in (("m7-readiness-old", "2026-12-17T14:01:00Z"),
                               ("m7-readiness-123", "2026-12-17T13:59:59Z")):
            line = json.dumps({"time": when, "req": {"actor_template_name": template},
                               "err": "wakeup probe 8081/readyz: connection refused"})
            p = subprocess.run(["python3", str(PROBE), "m7-readiness-123", "2026-12-17T14:00:00Z"],
                               input=line, text=True, capture_output=True)
            self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
