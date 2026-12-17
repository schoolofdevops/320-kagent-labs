#!/usr/bin/env python3
"""Hold a local, crash-released advisory lock across the entire M6 helper."""
import fcntl
import hashlib
import os
import stat
import sys

uid = sys.argv[2] if sys.argv[1] == "--verify" else sys.argv[1]
path = "/tmp/agenthub-m6-" + hashlib.sha256(uid.encode()).hexdigest() + ".lock"
try:
    if sys.argv[1] == "--verify":
        fd = int(sys.argv[3])
        held, named = os.fstat(fd), os.stat(path, follow_symlinks=False)
        if not stat.S_ISREG(named.st_mode) or (held.st_dev, held.st_ino) != (named.st_dev, named.st_ino):
            raise ValueError("invalid mutex descriptor")
    else:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("invalid mutex file")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if sys.argv[1] != "--verify":
        os.set_inheritable(fd, True)
        os.environ["M6_MUTEX_FD"] = str(fd)
        os.execv("/bin/bash", ["bash", *sys.argv[2:]])
except (OSError, ValueError) as exc:
    print(f"M6 local mutex unavailable; another run or recovery may be active: {exc}", file=sys.stderr)
    sys.exit(1)
