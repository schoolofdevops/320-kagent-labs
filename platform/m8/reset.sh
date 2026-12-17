#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 sh "$0" --clean
fi
cd "$(dirname "$0")"
if [ ! -f work/.m8-owned ] || [ -L work ]; then
  echo "No owned M8 work directory; refusing cleanup" >&2
  exit 1
fi
rm -rf -- work
echo "Removed M8 work directory"
