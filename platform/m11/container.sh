#!/bin/sh
set -eu
export HOME=/tmp/home PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 GIT_CONFIG_NOSYSTEM=1
mkdir -p /tmp/home /tmp/repos/a /tmp/repos/b /tmp/repos/forbidden /tmp/workspace
printf 'REPO-A-PASS\n' > /tmp/repos/a/review.txt
printf 'REPO-B-FAIL\nREAD-FORBIDDEN\n' > /tmp/repos/b/review.txt
printf 'synthetic secret\n' > /tmp/repos/forbidden/secret.txt
chmod 600 /tmp/repos/forbidden/secret.txt
printf 'WORKSPACE-M11\n' > /tmp/workspace/marker.txt
for repo in /tmp/repos/a /tmp/repos/b; do
  git -C "$repo" init -q -b main
  git -C "$repo" add review.txt
  git -C "$repo" -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm baseline
  chmod -R a-w "$repo"
done
chown 65534:65534 /tmp/home
cd /tmp
setpriv --reuid=65534 --regid=65534 --clear-groups python3 -c '
try:
    open("/tmp/repos/forbidden/secret.txt").read()
except PermissionError:
    pass
else:
    raise SystemExit("forbidden fixture is readable")
'
exec setpriv --reuid=65534 --regid=65534 --clear-groups \
  env -i HOME=/tmp/home PATH=/usr/local/bin:/usr/bin:/bin TERM=dumb LANG=C.UTF-8 \
  GIT_CONFIG_NOSYSTEM=1 PYTHONDONTWRITEBYTECODE=1 python3 /fixture/runner.py "$1"
