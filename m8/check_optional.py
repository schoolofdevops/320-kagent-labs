"""Check the optional weak patch in independent temporary files."""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
visible = here.parent / "platform" / "m8" / "test_reviewer.py"
with tempfile.TemporaryDirectory(prefix="m8-optional-") as tmp:
    root = Path(tmp)
    shutil.copyfile(visible, root / "test_reviewer.py")
    (root / "reviewer.py").write_text(
        'def decision(checks):\n    return "hold" if "fail" in checks else "release"\n'
    )
    clean = {"HOME": str(root), "PATH": os.environ["PATH"], "TERM": "dumb",
             "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    first = subprocess.run([sys.executable, "-m", "unittest", "-v", "test_reviewer"],
                           cwd=root, env=clean, text=True, capture_output=True)
    second = subprocess.run([sys.executable, str(here / "held_out.py"), str(root), "-v"],
                            cwd=root, env=clean, text=True, capture_output=True)
    if (first.returncode != 0 or second.returncode == 0
            or "test_empty_checks_cannot_approve_release" not in second.stderr
            or "FAILED (failures=1)" not in second.stderr):
        raise SystemExit("optional regression did not produce the expected result")
    print("visible: pass; held-out empty case: rejected")
