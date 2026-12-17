#!/bin/sh
set -eu
export HOME=/tmp/home PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8
mkdir -p "$HOME"
case "$1" in
  propose)
    python3 -u /fixture/messages_fixture.py --port 18080 >/tmp/endpoint.log 2>&1 &
    server=$!
    trap 'kill "$server" 2>/dev/null || true' EXIT
    python3 -c 'import socket,time
for i in range(100):
 try:
  s=socket.create_connection(("127.0.0.1",18080),.1); s.close(); break
 except OSError: time.sleep(.05)
else: raise SystemExit("fixture did not start")'
    cd /tmp
    { printf '%s\n' 'M8-SYNTHETIC-REVIEWER. Return only a unified diff for reviewer.py. Release only when checks are nonempty and all equal pass.'; cat /fixture/reviewer.py; } |
      env -i HOME=/tmp/home PATH=/usr/local/bin:/usr/bin:/bin TERM=dumb LANG=C.UTF-8 \
      ANTHROPIC_BASE_URL=http://127.0.0.1:18080 ANTHROPIC_API_KEY=synthetic-fixture-key \
      DISABLE_TELEMETRY=1 DISABLE_ERROR_REPORTING=1 DISABLE_NONESSENTIAL_MODEL_CALLS=1 \
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 \
      /fixture/claude -p --verbose --output-format stream-json --tools '' --no-session-persistence --model fixture
    cat /tmp/endpoint.log >&2
    ;;
  deny)
    git init -q -b main /tmp/seed
    printf 'synthetic baseline\n' >/tmp/seed/seed.txt
    git -C /tmp/seed -c user.name=Fixture -c user.email=fixture@example.invalid add seed.txt
    git -C /tmp/seed -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm baseline
    git clone -q --bare /tmp/seed /tmp/remote.git
    before=$(git --git-dir=/tmp/remote.git rev-parse refs/heads/main)
    chmod -R a-w /tmp/remote.git
    test "$(stat -c %u /tmp/remote.git)" = 0
    echo "remote owner: 0"
    mkdir /tmp/clienthome
    chown 65534:65534 /tmp/clienthome
    BEFORE="$before" setpriv --reuid=65534 --regid=65534 --clear-groups sh -c '
      set -eu
      export HOME=/tmp/clienthome GIT_CONFIG_NOSYSTEM=1
      git config --global --add safe.directory /tmp/remote.git
      test ! -w /tmp/remote.git/objects
      git clone -q /tmp/remote.git /tmp/clienthome/client
      cd /tmp/clienthome/client
      test "$(git rev-parse HEAD)" = "$BEFORE"
      printf "new change\n" > proof.txt
      git -c user.name=Fixture -c user.email=fixture@example.invalid add proof.txt
      git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm change
      test "$(git rev-parse HEAD)" != "$BEFORE"
      echo "identity: $(id -u); non-noop commit verified"
      if git push origin main >/tmp/clienthome/push.log 2>&1; then echo "unexpected push success" >&2; exit 1; fi
      cat /tmp/clienthome/push.log
      grep -q "unable to create temporary object directory" /tmp/clienthome/push.log
    '
    after=$(git --git-dir=/tmp/remote.git rev-parse refs/heads/main)
    test "$before" = "$after"
    echo "remote ref unchanged: $after"
    ;;
  *) exit 2 ;;
esac
