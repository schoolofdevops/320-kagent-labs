import importlib.util
import os
import pathlib
import subprocess
import sys
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "platform" / "m12"
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("m12_recover", ROOT / "recover.py")
recover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recover)


class RecoveryTests(unittest.TestCase):
    def test_forward_startup_partial_line_is_bounded(self):
        self.assertTrue(hasattr(recover, "wait_forward"), "bounded wait is not implemented")
        read_fd, write_fd = os.pipe()
        try:
            os.write(write_fd, b"Forwarding from 127.0.0.1:")
            with os.fdopen(read_fd, "rb") as stream:
                start = time.monotonic()
                with self.assertRaises((TimeoutError, ValueError)):
                    recover.wait_forward(stream, 18095, timeout=0.2)
                self.assertLess(time.monotonic() - start, 2)
        finally:
            os.close(write_fd)

    def test_not_found_must_be_definitive_grpc_error(self):
        self.assertTrue(hasattr(recover, "definitive_not_found"), "NotFound guard is not implemented")
        self.assertTrue(recover.definitive_not_found(1, "Error: rpc error: code = NotFound desc = session not found\n"))
        self.assertTrue(recover.definitive_not_found(1, "Error: get Session: rpc error: code = NotFound desc = Session not found\n"))
        self.assertFalse(recover.definitive_not_found(1, "connection failed; code = NotFound is mentioned\n"))
        self.assertFalse(recover.definitive_not_found(0, "rpc error: code = NotFound desc = session not found\n"))

    def test_interruption_controls_and_port_are_explicit(self):
        result = subprocess.run([sys.executable, str(ROOT / "run.py"), "--help"],
                                capture_output=True, text=True, check=True)
        for flag in ("--port", "--simulate-forward-loss", "--simulate-partial-cleanup"):
            self.assertIn(flag, result.stdout)
        result = subprocess.run([sys.executable, str(ROOT / "recover.py"), "--help"],
                                capture_output=True, text=True, check=True)
        self.assertIn("--port", result.stdout)


if __name__ == "__main__":
    unittest.main()
