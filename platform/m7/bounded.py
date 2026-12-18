#!/usr/bin/env python3
"""Run a command with a wall-clock deadline, including its child processes."""
import os
import signal
import subprocess
import sys

seconds = float(sys.argv[1])
proc = subprocess.Popen(sys.argv[2:], stdin=subprocess.DEVNULL, start_new_session=True)
try:
    sys.exit(proc.wait(timeout=seconds))
except subprocess.TimeoutExpired:
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    print(f"Command timed out after {seconds:g}s", file=sys.stderr)
    sys.exit(124)
