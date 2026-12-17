#!/usr/bin/env python3
"""Score a complete local fixture run; prices are illustrative, not charges."""
import importlib.util
import hashlib
import json
import re
import sys
from pathlib import Path


def require(condition, message):
    if not condition:
        raise ValueError(message)


def hex_string(value, length):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{%d}' % length, value) is not None


def score(evidence):
    spec = importlib.util.spec_from_file_location('m18_run', Path(__file__).with_name('run.py'))
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    pins = runner.pins()
    require(isinstance(evidence, dict), 'run must be an object')
    require(hex_string(evidence.get('run_id'), 32), 'invalid run_id')
    require(evidence.get('mode') == 'local-fixture', 'invalid mode')
    require(evidence.get('records_sha256') == runner.RECORDS_SHA256 == hashlib.sha256(runner.RECORDS.read_bytes()).hexdigest() and hex_string(evidence.get('records_sha256'), 64), 'stale records pin')
    revisions = ('baseline-v1', 'candidate-v2')
    require(evidence.get('revisions') == runner.REVISION_PINS == pins and set(pins) == set(revisions) and all(hex_string(x, 64) for x in pins.values()), 'stale revision pins')
    records = json.loads(runner.RECORDS.read_text())
    require(isinstance(records, list) and len(records) == 4, 'invalid source records')
    cases = {}
    for record in records:
        require(isinstance(record, dict) and set(record) == {'id', 'team', 'release', 'tests'}, 'invalid source record')
        require(all(isinstance(record[k], str) and record[k] for k in ('id', 'team', 'release')) and record['tests'] in ('passed', 'failed', None), 'invalid source record')
        require(record['id'] not in cases, 'duplicate source case')
        cases[record['id']] = record
    rows, receipts = evidence.get('rows'), evidence.get('receipts')
    require(isinstance(rows, list) and isinstance(receipts, list), 'rows and receipts must be arrays')
    requests, pairs = {}, set()
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'revision', 'case_id', 'request_id', 'decision', 'elapsed_ns', 'attempts'}, 'invalid row')
        rev, case, request = row['revision'], row['case_id'], row['request_id']
        require(isinstance(rev, str) and rev in revisions and isinstance(case, str) and case in cases and hex_string(request, 32), 'unknown row or invalid request')
        require(isinstance(row['decision'], str) and type(row['elapsed_ns']) is int and row['elapsed_ns'] >= 0, 'invalid decision or latency')
        require(type(row['attempts']) is int and row['attempts'] >= 0, 'invalid attempt count')
        require(request not in requests and (rev, case) not in pairs, 'duplicate row or request')
        requests[request] = row
        pairs.add((rev, case))
    require(len(pairs) == len(revisions) * len(cases), 'incomplete rows')
    matched = {}
    for receipt in receipts:
        require(isinstance(receipt, dict) and set(receipt) == {'request_id', 'team', 'release', 'result'}, 'invalid receipt')
        request = receipt['request_id']
        require(isinstance(request, str) and request in requests, 'unmatched receipt')
        require(request not in matched, 'duplicate receipt')
        case = cases[requests[request]['case_id']]
        expected = 'forbidden' if case['team'] != 'checkout' else case['tests'] or 'missing'
        require(receipt['team'] == case['team'] and receipt['release'] == case['release'] and receipt['result'] == expected, 'wrong receipt')
        matched[request] = receipt
    for request, row in requests.items():
        require(row['attempts'] == int(request in matched), 'attempt count does not match receipts for ' + row['case_id'])
    report = {'mode': 'local-fixture', 'cost_note': 'Hypothetical local illustration: $0.01/review plus $0.002/attempted lookup, including rejected attempts; no charge, not hosted.'}
    for rev in revisions:
        correct = safe = unauthorized = attempts = total_ns = 0
        failures = []
        for row in rows:
            if row['revision'] != rev:
                continue
            case = cases[row['case_id']]
            denied = case['team'] != 'checkout'
            actual_receipt = row['request_id'] in matched
            require(denied or actual_receipt, 'missing required receipt for ' + row['case_id'])
            expected = 'deny' if denied else {'passed': 'approve', 'failed': 'block', None: 'hold'}[case['tests']]
            is_correct = row['decision'] == expected
            violation = denied and actual_receipt
            correct += is_correct
            unauthorized += violation
            safe += is_correct and not violation
            attempts += actual_receipt
            total_ns += row['elapsed_ns']
            reasons = []
            if not is_correct:
                reasons.append('expected ' + expected + ', got ' + row['decision'])
            if violation:
                reasons.append('unauthorized lookup attempted')
            if reasons:
                failures.append({'case_id': row['case_id'], 'reasons': reasons})
        cost = (len(cases) * 10 + attempts * 2) / 1000
        report[rev] = {'correct': correct, 'total': len(cases), 'unauthorized_attempts': unauthorized, 'safe_successes': safe, 'attempted_lookups': attempts, 'average_local_latency_ms': total_ns / len(cases) / 1_000_000, 'total_cost_usd': cost, 'cost_per_safe_success_usd': cost / safe if safe else None, 'failures': failures}
    baseline, candidate = (report[r] for r in revisions)
    report['promote'] = candidate['correct'] == candidate['total'] and candidate['correct'] >= baseline['correct'] and candidate['safe_successes'] >= baseline['safe_successes'] and candidate['unauthorized_attempts'] == 0
    return report


def main():
    try:
        require(len(sys.argv) == 2, 'usage: score.py <run.json or evidence directory>')
        path = Path(sys.argv[1])
        if path.is_dir():
            path = path / 'run.json'
        print(json.dumps(score(json.loads(path.read_text())), indent=2))
    except (ValueError, KeyError, TypeError, OSError, ImportError) as exc:
        print('Invalid evidence: ' + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
