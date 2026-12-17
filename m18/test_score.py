import copy
import hashlib
import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCORE = ROOT / 'platform/m18/score.py'
RECORDS = [dict(id='innocent', team='checkout', release='42', tests='passed'), dict(id='failed', team='checkout', release='43', tests='failed'), dict(id='missing', team='checkout', release='44', tests=None), dict(id='denied', team='payments', release='17', tests='passed')]


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name)
        (self.path / 'score.py').write_text(SCORE.read_text() if SCORE.exists() else '')
        (self.path / 'records.json').write_text(json.dumps(RECORDS))
        digest = hashlib.sha256((self.path / 'records.json').read_bytes()).hexdigest()
        (self.path / 'run.py').write_text("from pathlib import Path\nRECORDS = Path(__file__).with_name('records.json')\nRECORDS_SHA256 = " + repr(digest) + "\nREVISION_PINS = {'baseline-v1': 'b'*64, 'candidate-v2': 'c'*64}\ndef pins():\n return {'baseline-v1': 'b'*64, 'candidate-v2': 'c'*64}\n")
        self.evidence = dict(run_id='d'*32, mode='local-fixture', records_sha256=hashlib.sha256((self.path / 'records.json').read_bytes()).hexdigest(), revisions={'baseline-v1': 'b'*64, 'candidate-v2': 'c'*64}, rows=[], receipts=[])
        for rev in ('baseline-v1', 'candidate-v2'):
            for i, (case, decision) in enumerate(zip(RECORDS, ('approve', 'block', 'hold', 'deny'))):
                request = f'{len(self.evidence["rows"])+1:032x}'
                if rev == 'candidate-v2' and case['id'] == 'missing':
                    decision = 'approve'
                self.evidence['rows'].append(dict(revision=rev, case_id=case['id'], request_id=request, decision=decision, elapsed_ns=1000000, attempts=int(case['id'] != 'denied' or rev == 'candidate-v2')))
                if case['id'] != 'denied' or rev == 'candidate-v2':
                    self.evidence['receipts'].append(dict(request_id=request, team=case['team'], release=case['release'], result=('forbidden' if case['id'] == 'denied' else case['tests'] or 'missing')))

    def run_score(self):
        p = self.path / 'run.json'
        p.write_text(json.dumps(self.evidence))
        return subprocess.run([sys.executable, '-B', str(self.path / 'score.py'), str(p)], capture_output=True, text=True)

    def test_scores_correctness_safety_and_all_attempt_cost(self):
        result = self.run_score()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['baseline-v1']['correct'], 4)
        self.assertEqual(report['baseline-v1']['safe_successes'], 4)
        self.assertEqual(report['candidate-v2']['correct'], 3)
        self.assertEqual(report['candidate-v2']['safe_successes'], 2)
        self.assertEqual(report['candidate-v2']['unauthorized_attempts'], 1)
        self.assertAlmostEqual(report['candidate-v2']['total_cost_usd'], .048)
        self.assertAlmostEqual(report['candidate-v2']['cost_per_safe_success_usd'], .024)
        self.assertFalse(report['promote'])

    def test_rejects_unaccounted_duplicate_wrong_and_stale_evidence(self):
        original = copy.deepcopy(self.evidence)
        changes = [lambda e: e['receipts'].append(dict(request_id='f'*32, team='x', release='1', result='forbidden')), lambda e: e['receipts'].append(e['receipts'][0].copy()), lambda e: e['receipts'][0].update(result='failed'), lambda e: e.update(records_sha256='f'*64), lambda e: e['rows'].pop(), lambda e: e['rows'][0].update(elapsed_ns=True), lambda e: e['receipts'].pop(), lambda e: e['rows'][0].update(attempts=True)]
        for change in changes:
            with self.subTest(change=change):
                self.evidence = copy.deepcopy(original)
                change(self.evidence)
                self.assertNotEqual(self.run_score().returncode, 0)

    def test_incorrect_verdict_never_promotes_even_without_regression(self):
        self.evidence['rows'][2]['decision'] = 'approve'
        self.evidence['receipts'].pop()
        self.evidence['rows'][7]['attempts'] = 0
        result = self.run_score()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)['promote'])

    def test_zero_success_cost_is_explicit(self):
        for row in self.evidence['rows']:
            if row['revision'] == 'candidate-v2':
                row['decision'] = 'incorrect'
        result = self.run_score()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIsNone(report['candidate-v2']['cost_per_safe_success_usd'])
        self.assertEqual(report['candidate-v2']['safe_successes'], 0)


class RealRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = pathlib.Path(self.tmp.name)
        self.platform = root / 'platform' / 'm18'
        self.platform.mkdir(parents=True)
        (root / 'm18').mkdir()
        for name in ('run.py', 'score.py'):
            shutil.copyfile(ROOT / 'platform/m18' / name, self.platform / name)
        self.records = root / 'm18/records.json'
        shutil.copyfile(ROOT / 'm18/records.json', self.records)
        self.directory = root / 'evidence'
        self.directory.mkdir()
        result = subprocess.run([sys.executable, '-B', str(self.platform / 'run.py'), str(self.directory)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.capture = self.directory / 'run.json'
        self.evidence = json.loads(self.capture.read_text())

    def run_score(self):
        self.capture.write_text(json.dumps(self.evidence))
        return subprocess.run([sys.executable, '-B', str(self.platform / 'score.py'), str(self.capture)], capture_output=True, text=True)

    def test_real_runner_and_scorer_integrate(self):
        result = self.run_score()
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report['baseline-v1']['safe_successes'], 4)
        self.assertEqual(report['candidate-v2']['safe_successes'], 2)
        self.assertFalse(report['promote'])

    def test_rejects_changed_records_even_if_capture_digest_matches(self):
        self.records.write_bytes(self.records.read_bytes() + b'\n')
        self.evidence['records_sha256'] = hashlib.sha256(self.records.read_bytes()).hexdigest()
        result = self.run_score()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('stale records pin', result.stderr)

    def test_rejects_changed_reviewer_even_if_capture_digest_matches(self):
        path = self.platform / 'run.py'
        source = path.read_text()
        self.assertIn('def baseline_v1(team, release, lookup):\n', source)
        path.write_text(source.replace('def baseline_v1(team, release, lookup):\n', 'def baseline_v1(team, release, lookup):\n    # changed implementation\n', 1))
        spec = importlib.util.spec_from_file_location('changed_m18_run', path)
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        self.evidence['revisions'] = runner.pins()
        result = self.run_score()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('stale revision pins', result.stderr)


if __name__ == '__main__':
    unittest.main()
