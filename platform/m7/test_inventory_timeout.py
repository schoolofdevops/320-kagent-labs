import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).parent


class InventoryTimeoutTest(unittest.TestCase):
    def run_case(self, stage, preflight=False):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            bins = root / 'bin'
            bins.mkdir()
            evidence = root / 'evidence'
            evidence.mkdir()
            config = root / 'config'
            config.write_text('fixture')
            token = 'a' * 32
            if not preflight:
                (evidence / 'target.json').write_text(json.dumps({'context': 'kind-lab', 'server': 'https://127.0.0.1:1234', 'uid': 'uid-123', 'token': token}))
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
 *" ate get actor-template "*) if [ "$STALL" = actor-template ]; then exec sleep 5; fi;;
 *" ate get actor "*) if [ "$STALL" = actor ]; then exec sleep 5; fi;;
 *" get "*" --ignore-not-found "*) :;;
 *" delete configmap m7-run-lock "*) touch "$HOME/lock-deleted";;
 *) echo "unexpected kubectl: $*" >&2; exit 1;;
esac
''',
            }
            for name, content in scripts.items():
                path = bins / name
                path.write_text(content)
                path.chmod(0o755)
            env = {'PATH': f'{bins}:{os.environ["PATH"]}', 'HOME': d, 'AGENTHUB_EVIDENCE_DIR': str(evidence), 'STALL': stage}
            args = ['bash', str(HERE / 'run.sh'), str(config), 'kind-lab', 'disposable']
            if not preflight:
                args.append('recover')
            try:
                proc = subprocess.run(args, env=env, capture_output=True, text=True, timeout=2.5)
            except subprocess.TimeoutExpired:
                self.fail(f'{stage} inventory is not bounded')
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(stage, proc.stderr)
            self.assertIn('timed out', proc.stderr)
            self.assertFalse((root / 'lock-deleted').exists())
            if not preflight:
                self.assertTrue((evidence / 'target.json').exists())
                self.assertFalse((evidence / 'cleanup.txt').exists())
                env['STALL'] = ''
                recovery = subprocess.run(args, env=env, capture_output=True, text=True, timeout=8)
                self.assertEqual(recovery.returncode, 0, recovery.stderr)
                self.assertTrue((root / 'lock-deleted').exists())
                self.assertTrue((evidence / 'cleanup.txt').exists())

    def test_cleanup_inventory_stalls_retain_lock_and_recover(self):
        for stage in ('actor', 'actor-template'):
            with self.subTest(stage=stage):
                self.run_case(stage)

    def test_preflight_inventory_stalls_before_mutation(self):
        for stage in ('actor', 'actor-template'):
            with self.subTest(stage=stage):
                self.run_case(stage, preflight=True)


if __name__ == '__main__':
    unittest.main()
