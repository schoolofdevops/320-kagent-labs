#!/usr/bin/env python3
"""Compare bounded local batches against a synthetic release-42 lookup.

The provider gate and receipts belong to this local fixture; neither measures
a hosted service. Clients wait for each attempt before submitting another.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
from pathlib import Path
import platform
import threading
import time
import uuid

from report import summarize, table


TASKS = 24
SERVICE_MS = 100
BATCHES = (
    ("serial", 1, 4, 4),
    ("parallel", 4, 4, 4),
    ("constrained", 4, 1, 4),
    ("limited", 4, 4, 2),
)


def run_batch(name, clients, workers, provider_limit, run_id):
    if name == "limited" and (clients < 4 or workers < 4):
        raise ValueError("limited batch requires at least four clients and workers")
    gate = threading.BoundedSemaphore(provider_limit)
    gate_lock = threading.Lock()
    events = itertools.count()
    # The first four limited requests all try the gate before any can leave.
    first_wave = threading.Barrier(4) if name == "limited" else None
    counter = itertools.count()
    counter_lock = threading.Lock()
    rows = []
    receipts = []
    result_lock = threading.Lock()

    def lookup(task_id, first):
        with gate_lock:
            admitted = gate.acquire(blocking=False)
            entered = time.monotonic_ns()
            entered_seq = next(events)
        try:
            if first:
                first_wave.wait(timeout=5)
            if admitted:
                time.sleep(SERVICE_MS / 1000)
        finally:
            with gate_lock:
                left = time.monotonic_ns()
                left_seq = next(events)
                if admitted:
                    gate.release()
        status = 200 if admitted else 429
        receipt = {
            "id": task_id, "release": "42", "status": status,
            "entered_ns": entered, "left_ns": left,
            "entered_seq": entered_seq, "left_seq": left_seq,
        }
        with result_lock:
            receipts.append(receipt)
        return status

    def attempt(task_id, submitted, first):
        started = time.monotonic_ns()
        status = lookup(task_id, first)
        row = {
            "id": task_id, "release": "42", "submitted_ns": submitted,
            "started_ns": started, "finished_ns": time.monotonic_ns(),
            "status": status,
        }
        with result_lock:
            rows.append(row)

    def client():
        while True:
            with counter_lock:
                index = next(counter)
            if index >= TASKS:
                return
            task_id = f"{run_id}-{name}-{index:02d}"
            submitted = time.monotonic_ns()
            worker_pool.submit(attempt, task_id, submitted,
                               first_wave is not None and index < 4).result()

    start = time.monotonic_ns()
    with ThreadPoolExecutor(max_workers=workers) as worker_pool:
        with ThreadPoolExecutor(max_workers=clients) as client_pool:
            futures = [client_pool.submit(client) for _ in range(clients)]
            for future in futures:
                future.result()
    end = time.monotonic_ns()
    return {
        "name": name, "run_id": run_id, "clients": clients,
        "workers": workers, "provider_limit": provider_limit,
        "service_ms": SERVICE_MS, "first_wave": 4 if first_wave else 0,
        "start_ns": start, "end_ns": end,
        "rows": rows, "receipts": receipts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path, help="existing owned empty directory")
    args = parser.parse_args()
    directory = args.evidence
    if (directory.is_symlink() or not directory.is_dir()
            or directory.stat().st_uid != os.getuid() or any(directory.iterdir())):
        parser.error("evidence must be an existing, owned, empty directory (not a symlink)")

    run_id = uuid.uuid4().hex
    environment = {
        "run_id": run_id,
        "python": platform.python_version(),
        "os": platform.platform(),
        "cpu": platform.processor() or platform.machine(),
        "cpu_count": os.cpu_count(),
        "monotonic_resolution_seconds": time.get_clock_info("monotonic").resolution,
        "service_ms": SERVICE_MS,
        "tasks_per_batch": TASKS,
    }
    (directory / "env.json").write_text(json.dumps(environment, indent=2) + "\n")
    batches = []
    for name, clients, workers, limit in BATCHES:
        batch = run_batch(name, clients, workers, limit, run_id)
        (directory / f"{name}.json").write_text(json.dumps(batch, indent=2) + "\n")
        batches.append(batch)
    print(table([summarize(batch) for batch in batches]))


if __name__ == "__main__":
    main()
