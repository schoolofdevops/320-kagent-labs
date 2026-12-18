import copy
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent
# Captured from the isolated positive run supplied for this repair.
EVIDENCE = HERE / 'repair-fixtures'


class RepairGateTest(unittest.TestCase):
    def run_gate(self, answer='repair\n', mutate=None):
        broken = json.loads((EVIDENCE / 'broken.json').read_text())
        recovered = json.loads((EVIDENCE / 'recovered.json').read_text())
        current = copy.deepcopy(broken)
        harness = {'metadata': {'name': 'm7-readiness', 'namespace': 'kagent', 'labels': broken['metadata']['labels']}, 'spec': {'workload': {'command': ['/app/.venv/bin/python', '-m', 'http.server', '8080']}}}
        if mutate:
            mutate(current, harness, recovered)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name, data in [('broken.json', broken), ('current.json', current), ('recovered-fixture.json', recovered), ('harness.json', harness), ('probe.json', json.loads((EVIDENCE / 'probe.json').read_text()))]:
                (root / name).write_text(json.dumps(data))
            # Exercise the actual recovery portion, with only Kubernetes calls substituted.
            script = (HERE / 'run.sh').read_text()
            start = script.index('jq -e \'.err | contains(')
            snippet = script[start:]
            wrapper = '''set -Eeuo pipefail
out=$1
token=$2
K=(fake_kubectl)
sleep() { SECONDS=$deadline; }
fake_kubectl() {
  case "$*" in
    'get agent m7-readiness -o json') if [[ -f "$out/patched" ]]; then cat "$out/recovered-fixture.json"; else cat "$out/current.json"; fi ;;
    'get agent m7-readiness -o json --request-timeout=5s') cat "$out/recovered-fixture.json" ;;
    'get harness m7-readiness -o json') cat "$out/harness.json" ;;
    'patch harness '*) echo PATCH; touch "$out/patched" ;;
    *) echo "unexpected kubectl: $*" >&2; return 1 ;;
  esac
}
revision=$(jq -r .status.desiredRevision "$out/broken.json")
''' + snippet
            proc = subprocess.run(['bash', '-c', wrapper, 'test', d, broken['metadata']['labels']['m7-run']], input=answer, text=True, capture_output=True, timeout=8, env={'PATH': os.environ['PATH'], 'HOME': d})
            return proc, (root / 'patched').exists(), (root / 'recovered.json').exists()

    def test_prompt_and_saved_error_precede_patch(self):
        proc, patched, saved = self.run_gate()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(patched and saved)
        self.assertIn('connection refused', proc.stdout)
        self.assertIn('Current Harness command: /app/.venv/bin/python -m http.server 8080', proc.stdout)
        self.assertLess(proc.stdout.index('Current Harness command:'), proc.stdout.index('Type repair'))
        self.assertIn('Type repair to restore the adapter:', proc.stdout)
        self.assertLess(proc.stdout.index('connection refused'), proc.stdout.index('Type repair to restore the adapter:'))
        self.assertLess(proc.stdout.index('Type repair to restore the adapter:'), proc.stdout.index('PATCH'))

    def test_wrong_response_never_patches(self):
        proc, patched, saved = self.run_gate('no\n')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(patched or saved)

    def test_eof_never_patches(self):
        proc, patched, saved = self.run_gate('')
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(patched or saved)

    def test_stale_agent_uid_or_revision_and_unowned_harness_refused(self):
        def uid(a, h, r): a['metadata']['uid'] = 'another'
        def rev(a, h, r): a['status']['desiredRevision'] = 'f' * 64
        def owner(a, h, r): h['metadata']['labels']['m7-run'] = 'other'
        def command(a, h, r): h['spec']['workload']['command'] = ['other']
        for mutate in (uid, rev, owner, command):
            with self.subTest(mutate=mutate.__name__):
                proc, patched, saved = self.run_gate(mutate=mutate)
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(patched or saved)

    def test_recovered_other_uid_rejected(self):
        def mutate(a, h, r): r['metadata']['uid'] = 'another'
        proc, patched, saved = self.run_gate(mutate=mutate)
        self.assertNotEqual(proc.returncode, 0)
        self.assertTrue(patched)
        self.assertFalse(saved)

    def test_stale_or_mismatched_recovery_pins_never_saved(self):
        def mismatch(a, h, r): r['status']['latestSuccessfulRevision'] = 'f' * 64
        def old(a, h, r): r['status']['desiredRevision'] = r['status']['latestSuccessfulRevision'] = a['status']['desiredRevision']
        def stale(a, h, r): r['status']['observedGeneration'] = 0
        for mutate in (mismatch, old, stale):
            with self.subTest(mutate=mutate.__name__):
                proc, patched, saved = self.run_gate(mutate=mutate)
                self.assertNotEqual(proc.returncode, 0)
                self.assertTrue(patched)
                self.assertFalse(saved)
                self.assertIn('Timed out', proc.stderr)


if __name__ == '__main__':
    unittest.main()
