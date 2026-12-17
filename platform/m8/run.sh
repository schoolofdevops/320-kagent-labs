#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
    GIT_CONFIG_NOSYSTEM=1 PYTHONDONTWRITEBYTECODE=1 sh "$0" --clean "$@"
fi
shift
cd "$(dirname "$0")"
action=${1:-}
image=python:3.12-bookworm@sha256:d1f53c761efb83cc3c238a8ee02e85384c7482f2b282fcbc817e5a38e3d55cd7
case "$action" in
  baseline)
    cd work/repo
    python3 -m unittest -v test_reviewer
    ;;
  propose)
    test -f work/.m8-owned
    docker run --rm --network none --read-only --cap-drop ALL --user=65534:65534 \
      --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=256m \
      --mount "type=bind,src=$PWD/container.sh,dst=/fixture/container.sh,readonly" \
      --mount "type=bind,src=$PWD/messages_fixture.py,dst=/fixture/messages_fixture.py,readonly" \
      --mount "type=bind,src=$PWD/work/claude,dst=/fixture/claude,readonly" \
      --mount "type=bind,src=$PWD/work/repo/reviewer.py,dst=/fixture/reviewer.py,readonly" \
      --entrypoint /bin/sh "$image" /fixture/container.sh propose > work/turn.jsonl
    python3 extract_patch.py < work/turn.jsonl
    ;;
  managed)
    test "$#" -eq 4
    python3 managed/run.py "$2" "$3" "$4"
    ;;
  inspect)
    test "$#" -eq 2
    python3 -c 'import json,pathlib,sys
p=pathlib.Path(sys.argv[1])
print("task:", json.loads((p/"invoke.json").read_text())["task"]["status"]["state"])
print("fixture:", (p/"fixture.log").read_text().strip())
print("session:", json.loads((p/"session-deleted.json").read_text())["session"]["state"])
print("cleanup:", (p/"cleanup.txt").read_text().strip())' "$2"
    ;;
  compare|apply|tests)
    test "$#" -eq 2
    python3 extract_patch.py < work/turn.jsonl > work/change.patch
    cmp work/change.patch "$2"
    echo "Local and managed patches match the pinned fixture."
    if [ "$action" = apply ]; then
      git -C work/repo apply --check "$PWD/work/change.patch"
      git -C work/repo apply "$PWD/work/change.patch"
      git -C work/repo diff -- reviewer.py
    elif [ "$action" = tests ]; then
      cmp work/repo/reviewer.py expected_reviewer.py
      (cd work/repo && python3 -m unittest -v test_reviewer)
      python3 ../../m8/held_out.py work/repo
    fi
    ;;
  regression)
    (cd work/repo && python3 -m unittest -v test_reviewer)
    python3 ../../m8/held_out.py work/repo
    ;;
  deny)
    docker run --rm --network none --read-only --cap-drop ALL \
      --cap-add=CHOWN --cap-add=SETUID --cap-add=SETGID --user=0:0 \
      --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=256m \
      --mount "type=bind,src=$PWD/container.sh,dst=/fixture/container.sh,readonly" \
      --entrypoint /bin/sh "$image" /fixture/container.sh deny
    ;;
  *) echo "usage: sh run.sh baseline|propose|managed CONFIG CONTEXT EVIDENCE|compare PATCH|apply PATCH|tests PATCH|regression|deny" >&2; exit 2 ;;
esac
