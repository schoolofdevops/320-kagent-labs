import os
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).parent
RUN = (HERE / 'run.sh').read_text()
ENV = {'PATH': os.environ['PATH'], 'HOME': os.path.expanduser('~')}


class RegistryAddressTest(unittest.TestCase):
    def check_address(self, address, optimized=False):
        start = RUN.index('ip=$(docker inspect m7-registry')
        end = RUN.index('docker inspect m7-registry --format', start + 10)
        script = 'docker() { printf "%s\\n" "$1"; }\n' # Override below without consuming stdin.
        script = 'docker() { printf "%s\\n" "$ADDRESS"; }\n' + RUN[start:end]
        env = dict(ENV, ADDRESS=address)
        if optimized:
            env['PYTHONOPTIMIZE'] = '1'
        return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True)

    def test_private_addresses_and_invalid_addresses(self):
        for address, valid in [('10.2.3.4', True), ('172.18.0.3', True), ('192.168.2.5', True), ('', False), ('172.999.1.1', False), ('8.8.8.8', False), ('::1', False)]:
            with self.subTest(address=address):
                proc = self.check_address(address)
                self.assertEqual(proc.returncode == 0, valid, proc.stderr)

    def test_optimized_python_rejects_public_address(self):
        proc = self.check_address('8.8.8.8', optimized=True)
        self.assertNotEqual(proc.returncode, 0)


if __name__ == '__main__':
    unittest.main()

class TimeoutTest(unittest.TestCase):
    def test_portable_timeout_stops_stalled_process(self):
        helper = HERE / 'bounded.py'
        self.assertTrue(helper.exists(), 'bounded command helper is missing')
        result = subprocess.run(['python3', str(helper), '0.1', 'python3', '-c', 'import time; time.sleep(10)'], env=ENV, capture_output=True, text=True, timeout=3)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('timed out', result.stderr)

    def test_gettask_has_deadline_and_diagnostic(self):
        line = next(line for line in RUN.splitlines() if 'curl -fsS' in line)
        self.assertIn('--max-time', line)
        self.assertIn('GetTask', line.split(' > ')[-1])

    def test_gettask_timeout_reports_stage(self):
        import tempfile
        line = next(line for line in RUN.splitlines() if 'curl -fsS' in line)
        with tempfile.TemporaryDirectory() as d:
            script = '''set -o pipefail
task=fixture
port=18087
out=$1
curl() {
  case " $* " in *" --max-time 30 "*) sleep 0.1; return 28;; *) return 99;; esac
}
''' + line
            proc = subprocess.run(['bash', '-c', script, 'test', d], env=ENV, capture_output=True, text=True, timeout=3)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn('GetTask failed or timed out', proc.stderr)

class CleanupStallTest(unittest.TestCase):
    def exercise(self, stage):
        import json
        import tempfile
        import sys
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bins = root / 'bin'
            bins.mkdir()
            evidence = root / 'evidence'
            evidence.mkdir()
            config = root / 'config'
            config.write_text('fixture')
            token = 'a' * 32
            (evidence / 'target.json').write_text(json.dumps({'context': 'kind-lab', 'server': 'https://127.0.0.1:1234', 'uid': 'uid-123', 'token': token}))
            if stage.startswith('session'):
                (evidence / 'session-requested').touch()
                (evidence / 'session.json').write_text(json.dumps({'session': {'id': '01a2846f-0113-72d8-bab7-77d9a4604b69', 'creator': 'admin@kagent.dev', 'agent': {'ref': {'name': 'm7-reviewer', 'namespace': 'kagent'}}}}))
            else:
                (evidence / 'objects-requested').touch()
            scripts = {
                'python3': f'''#!/bin/sh
if [ "${{1##*/}}" = bounded.py ]; then
  helper=$1; shift 2; exec "{sys.executable}" "$helper" 0.5 "$@"
fi
exec "{sys.executable}" "$@"
''',
                'kind': '#!/bin/sh\nif [ "$2" = clusters ]; then echo lab; else echo fixture; fi\n',
                'kubectl': '''#!/bin/sh
case " $* " in
 *" config view "*) echo https://127.0.0.1:1234;;
 *" get namespace "*) echo uid-123;;
 *" get configmap m7-run-lock "*) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa;;
 *" port-forward "*) echo "Forwarding from 127.0.0.1:18087 -> 8083"; exec sleep 15;;
 *" get agent/m7-reviewer "*" -o json "*) echo '{"metadata":{"labels":{"m7-run":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}}';;
 *" get agent/m7-reviewer "*" -o name "*) echo agent/m7-reviewer;;
 *" get "*" -o name "*) :;;
 *" delete agent/m7-reviewer "*" --timeout=60s "*" --request-timeout=10s "*) sleep 0.1; echo 'simulated timeout' >&2; exit 1;;
 *" delete configmap m7-run-lock "*) touch "$HOME/lock-deleted";;
 *) echo "unexpected kubectl: $*" >&2; exit 1;;
esac
''',
                'kagent': '''#!/bin/sh
case "$STAGE:$*" in
 session-delete:*" session delete "*) exec sleep 15;;
 session-confirm:*" session delete "*) echo 'rpc error: code = NotFound' >&2; exit 1;;
 session-confirm:*" session get "*) exec sleep 15;;
 *) exit 1;;
esac
''',
            }
            for name, content in scripts.items():
                path = bins / name
                path.write_text(content)
                path.chmod(0o755)
            env = {'PATH': f'{bins}:{os.environ["PATH"]}', 'HOME': d, 'AGENTHUB_EVIDENCE_DIR': str(evidence), 'STAGE': stage}
            proc = subprocess.run(['bash', str(HERE / 'run.sh'), str(config), 'kind-lab', 'disposable', 'recover'], env=env, capture_output=True, text=True, timeout=8)
            if (evidence / 'delete-error.txt').exists():
                proc.stderr += (evidence / 'delete-error.txt').read_text()
            return proc, (root / 'lock-deleted').exists(), (evidence / 'target.json').exists()

    def test_stalled_session_delete_and_confirmation_keep_lock(self):
        for stage, message in [('session-delete', 'Session deletion failed'), ('session-confirm', 'Session deletion confirmation failed')]:
            with self.subTest(stage=stage):
                proc, deleted, evidence = self.exercise(stage)
                self.assertNotEqual(proc.returncode, 0)
                self.assertIn(message, proc.stderr)
                self.assertFalse(deleted)
                self.assertTrue(evidence)

    def test_timed_out_object_delete_keeps_lock(self):
        proc, deleted, evidence = self.exercise('object')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('Cleanup delete failed or timed out for agent/m7-reviewer', proc.stderr)
        self.assertFalse(deleted)
        self.assertTrue(evidence)
