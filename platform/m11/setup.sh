#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 sh "$0" --clean "$@"
fi
shift
cd "$(dirname "$0")"
if [ "${1:-}" = "--reset" ] && [ "$#" -eq 1 ]; then
  if [ ! -e work ] && [ ! -L work ]; then exit 0; fi
  if [ -L work ] || [ ! -d work ] || [ -L work/.m11-owned ] || [ ! -f work/.m11-owned ]; then
    echo "refusing to remove unowned work" >&2
    exit 1
  fi
  rm -rf work
  exit 0
fi
[ "$#" -eq 0 ] || { echo "usage: sh setup.sh [--reset]" >&2; exit 2; }
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=x64 ;;
  *) echo "unsupported architecture" >&2; exit 1 ;;
esac
if [ -e work ]; then echo "work already exists" >&2; exit 1; fi
mkdir work
touch work/.m11-owned
mkdir work/home
env -i HOME="$PWD/work/home" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
  npm install --prefix "$PWD/work/npm" --ignore-scripts --no-audit --no-fund --force \
  "@anthropic-ai/claude-code-linux-${arch}@2.1.285"
cp "work/npm/node_modules/@anthropic-ai/claude-code-linux-${arch}/claude" work/claude
chmod 755 work/claude
echo "M11 binary ready"
