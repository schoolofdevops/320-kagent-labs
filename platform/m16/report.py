#!/usr/bin/env python3
"""Validate and summarize the saved M16 fixture evidence, without network access.

Times in summaries are milliseconds, except elapsed_s and throughput_per_s.
p95 is the nearest-rank observation (ceil(0.95 * N)), not an interpolation.
Queue is started - submitted; execution is finished - started; end-to-end is
finished - submitted. All attempts, including 429s, enter those three p95s;
p95_success_ms uses only 200s. Throughput is successful tasks / whole batch
wall time, not attempts / active time. Empty success p95 is None.
"""

import json
import math
import re
import sys
from pathlib import Path

CONFIGS = {
    "serial": (1, 4, 4),
    "parallel": (4, 4, 4),
    "constrained": (4, 1, 4),
    "limited": (4, 4, 2),
}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _integer(value):
    return type(value) is int and value >= 0


def _peak(intervals):
    # End before start at the same instant: intervals are [start, end).
    events = sorted((t, delta) for start, end in intervals if end > start
                    for t, delta in ((start, 1), (end, -1)))
    current = peak = 0
    for _, delta in events:
        current += delta
        peak = max(peak, current)
    return peak


def _p95(values):
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] / 1_000_000 if values else None


def summarize(batch):
    """Validate one raw batch and return a summary dictionary; raise ValueError."""
    _require(isinstance(batch, dict), "batch must be an object")
    name = batch.get("name")
    _require(name in CONFIGS, "unknown batch name")
    _require(isinstance(batch.get("run_id"), str) and
             re.fullmatch(r"[0-9a-f]{32}", batch["run_id"]) is not None,
             "run_id must be 32 lowercase hex characters")
    for field in ("clients", "workers", "provider_limit", "service_ms", "start_ns", "end_ns"):
        _require(_integer(batch.get(field)), f"{field} must be a nonnegative integer")
    _require(tuple(batch[x] for x in ("clients", "workers", "provider_limit")) == CONFIGS[name],
             f"incorrect limits for {name}")
    _require(batch["service_ms"] == 100, "service_ms must be 100")
    _require(type(batch.get("first_wave")) is int and
             batch["first_wave"] == (4 if name == "limited" else 0),
             f"invalid first_wave for {name}")
    _require(batch["start_ns"] < batch["end_ns"], "invalid batch interval")
    rows, receipts = batch.get("rows"), batch.get("receipts")
    _require(isinstance(rows, list) and len(rows) == 24, "expected 24 rows")
    _require(isinstance(receipts, list) and len(receipts) == 24, "expected 24 receipts")

    def indexed(items, label):
        result = {}
        for item in items:
            _require(isinstance(item, dict), f"{label} must be objects")
            ident = item.get("id")
            _require(isinstance(ident, str) and bool(ident), f"invalid {label} id")
            _require(ident not in result, f"duplicate {label} id: {ident}")
            _require(item.get("release") == "42", f"invalid {label} release")
            _require(type(item.get("status")) is int and item["status"] in (200, 429),
                     f"invalid {label} status")
            result[ident] = item
        return result

    by_id = indexed(rows, "row")
    received = indexed(receipts, "receipt")
    _require(by_id.keys() == received.keys(), "row and receiver IDs differ")
    _require(set(by_id) == {f'{batch["run_id"]}-{name}-{i:02d}' for i in range(24)},
             "task IDs do not match run_id, batch name and indices 00..23")
    outstanding, working, events = [], [], []
    e2e, successes, queue, execution = [], [], [], []
    for ident, row in by_id.items():
        receipt = received[ident]
        _require(row["status"] == receipt["status"], f"status mismatch: {ident}")
        for field in ("submitted_ns", "started_ns", "finished_ns"):
            _require(_integer(row.get(field)), f"invalid {field}: {ident}")
        for field in ("entered_ns", "left_ns"):
            _require(_integer(receipt.get(field)), f"invalid {field}: {ident}")
        for field in ("entered_seq", "left_seq"):
            _require(_integer(receipt.get(field)), f"invalid {field}: {ident}")
        _require(receipt["entered_seq"] < receipt["left_seq"], f"event order reversed: {ident}")
        submitted, started, finished = (row[k] for k in ("submitted_ns", "started_ns", "finished_ns"))
        entered, left = receipt["entered_ns"], receipt["left_ns"]
        _require(batch["start_ns"] <= submitted <= started <= entered <= left <= finished <= batch["end_ns"],
                 f"invalid timestamp containment: {ident}")
        if row["status"] == 200:
            _require(left - entered >= 100_000_000, f"successful service too short: {ident}")
            successes.append(finished - submitted)
        events.extend(((receipt["entered_seq"], entered, True, row["status"], ident),
                       (receipt["left_seq"], left, False, row["status"], ident)))
        outstanding.append((submitted, finished))
        working.append((started, finished))
        e2e.append(finished - submitted)
        queue.append(started - submitted)
        execution.append(finished - started)
    events.sort()
    _require([event[0] for event in events] == list(range(48)),
             "provider event sequences must be unique and continuous 0..47")
    _require(all(events[i][1] <= events[i + 1][1] for i in range(47)),
             "provider event timestamps decrease by sequence")
    active = peak_provider = 0
    for _, _, entering, status, ident in events:
        if status == 200:
            active += 1 if entering else -1
            _require(0 <= active <= batch["provider_limit"], "provider concurrency exceeded")
            peak_provider = max(peak_provider, active)
        elif entering:
            _require(active == batch["provider_limit"], f"429 without provider saturation: {ident}")
    _require(active == 0, "provider occupancy did not return to zero")
    if name == "limited":
        first_ids = {f'{batch["run_id"]}-{name}-{i:02d}' for i in range(4)}
        _require(all(event[2] for event in events[:4]) and
                 {event[4] for event in events[:4]} == first_ids and not events[4][2],
                 "first-wave must be the first four entries, followed by a departure")
    peak_outstanding, peak_workers = map(_peak, (outstanding, working))
    _require(peak_outstanding <= batch["clients"], "client concurrency exceeded")
    _require(peak_workers <= batch["workers"], "worker concurrency exceeded")
    _require(peak_provider <= batch["provider_limit"], "provider concurrency exceeded")
    _require(name == "limited" or len(successes) == 24, "unexpected provider 429")
    if name == "limited":
        _require(0 < len(successes) < 24, "limited batch must have both 200 and 429")
    elapsed = (batch["end_ns"] - batch["start_ns"]) / 1_000_000_000
    return dict(name=name, attempted=24, completed=len(successes), errors=24-len(successes),
                elapsed_s=elapsed, throughput_per_s=len(successes)/elapsed,
                peak_outstanding=peak_outstanding, peak_workers=peak_workers,
                peak_provider=peak_provider, p95_end_to_end_ms=_p95(e2e),
                p95_success_ms=_p95(successes), p95_queue_ms=_p95(queue),
                p95_execution_ms=_p95(execution))


def table(summaries):
    """Return a compact table of summaries from summarize()."""
    columns = (("batch", "name"), ("try", "attempted"), ("ok", "completed"),
               ("429", "errors"), ("sec", "elapsed_s"), ("ok/s", "throughput_per_s"),
               ("client", "peak_outstanding"), ("worker", "peak_workers"),
               ("provider", "peak_provider"), ("all p95", "p95_end_to_end_ms"),
               ("ok p95", "p95_success_ms"), ("queue", "p95_queue_ms"),
               ("exec", "p95_execution_ms"))
    def render(value):
        return "-" if value is None else f"{value:.2f}" if isinstance(value, float) else str(value)
    lines = [[title for title, _ in columns]]
    lines += [[render(summary[key]) for _, key in columns] for summary in summaries]
    widths = [max(len(row[i]) for row in lines) for i in range(len(columns))]
    return "\n".join("  ".join(value.ljust(widths[i]) for i, value in enumerate(row)).rstrip()
                     for row in lines)


def validate_environment(environment, run_id):
    """Validate metadata and bind it to the batch run."""
    _require(isinstance(environment, dict), "env.json must be an object")
    _require(environment.get("run_id") == run_id, "env.json run_id differs from batches")
    for key, expected in (("tasks_per_batch", 24), ("service_ms", 100)):
        _require(type(environment.get(key)) is int and environment[key] == expected,
                 f"invalid env.json {key}")
    for key in ("python", "os", "cpu"):
        _require(isinstance(environment.get(key), str) and bool(environment[key].strip()),
                 f"invalid env.json {key}")
    count = environment.get("cpu_count")
    _require(type(count) is int and count > 0, "invalid env.json cpu_count")
    resolution = environment.get("monotonic_resolution_seconds")
    _require(type(resolution) in (int, float) and math.isfinite(resolution) and resolution > 0,
             "invalid env.json monotonic_resolution_seconds")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print("usage: python3 -B platform/m16/report.py EVIDENCE", file=sys.stderr)
        return 2
    try:
        root = Path(args[0])
        batches = [json.loads((root / f"{name}.json").read_text()) for name in CONFIGS]
        summaries = [summarize(batch) for batch in batches]
        _require([b["name"] for b in batches] == list(CONFIGS), "file and batch names differ")
        _require(len({b["run_id"] for b in batches}) == 1, "run_id differs across batches")
        validate_environment(json.loads((root / "env.json").read_text()), batches[0]["run_id"])
        ids = [row["id"] for b in batches for row in b["rows"]]
        _require(len(ids) == len(set(ids)), "task IDs reused across batches")
        print(table(summaries))
        print("\np95 (ms): nearest rank ceil(0.95 × N); all attempts include 429s.")
        print("Queue = started - submitted; execution = finished - started.")
        print("Throughput = successful tasks / whole batch elapsed time.")
        print("Worker constraints can increase queue time; 429s are provider rejections.")
        print("Limited synchronized the first four gate decisions; this is not a pure one-factor speed comparison.")
        return 0
    except (OSError, ValueError, TypeError) as exc:
        print(f"invalid evidence: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
