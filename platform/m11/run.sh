#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
    DOCKER_HOST="${DOCKER_HOST-}" DOCKER_CONTEXT="${DOCKER_CONTEXT-}" sh "$0" --clean "$@"
fi
shift
[ "$#" -eq 1 ] || { echo "usage: sh platform/m11/run.sh core|fresh" >&2; exit 2; }
case "$1" in core|fresh) ;; *) echo "invalid action" >&2; exit 2 ;; esac
cd "$(dirname "$0")"
python3 -c 'import hashlib,pathlib,sys
expected=pathlib.Path("skill.sha256").read_text().strip()
actual=hashlib.sha256(pathlib.Path("plugin/skills/review/SKILL.md").read_bytes()).hexdigest()
if actual != expected: sys.exit("skill checksum mismatch")'
test -f work/claude
stage=$(mktemp -d)
chmod 755 "$stage"
cid=
cleanup() {
  status=$?
  trap - EXIT
  if [ -n "$cid" ]; then
    if ! docker rm -f "$cid" >/dev/null; then
      echo "container cleanup failed: $cid" >&2
      [ "$status" -ne 0 ] || status=1
    fi
  fi
  if ! rm -rf "$stage"; then
    echo "staging cleanup failed: $stage" >&2
    [ "$status" -ne 0 ] || status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
cp container.sh fixture.py runner.py work/claude "$stage/"
cp -R plugin "$stage/plugin"
image=python:3.12-bookworm@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7
cid=$(docker create --network none --cap-drop ALL \
  --cap-add CHOWN --cap-add SETUID --cap-add SETGID --user 0:0 \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=256m \
  --entrypoint /bin/sh "$image" /fixture/container.sh "$1")
docker cp "$stage" "$cid:/fixture"
docker start -a "$cid"
