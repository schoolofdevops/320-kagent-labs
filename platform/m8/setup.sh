#!/bin/sh
set -eu
if [ "${1:-}" != "--clean" ]; then
  exec env -i HOME="$HOME" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
    GIT_CONFIG_NOSYSTEM=1 PYTHONDONTWRITEBYTECODE=1 sh "$0" --clean
fi
cd "$(dirname "$0")"
if [ -e work ]; then echo "work already exists; run reset.sh first" >&2; exit 1; fi
case "$(uname -m)" in
  arm64|aarch64) arch=arm64 ;;
  x86_64|amd64) arch=x64 ;;
  *) echo "unsupported architecture" >&2; exit 1 ;;
esac
mkdir -p work/home work/repo
touch work/.m8-owned
cp reviewer.py test_reviewer.py work/repo/
env -i HOME="$PWD/work/home" PATH="$PATH" TERM=dumb LANG=C.UTF-8 \
  npm install --prefix "$PWD/work/npm" --ignore-scripts --no-audit --no-fund --force \
  "@anthropic-ai/claude-code-linux-${arch}@2.1.285"
cp "work/npm/node_modules/@anthropic-ai/claude-code-linux-${arch}/claude" work/claude
chmod 755 work/claude
env -i HOME="$PWD/work/home" PATH="$PATH" TERM=dumb LANG=C.UTF-8 GIT_CONFIG_NOSYSTEM=1 \
  git -C work/repo init -q -b main
env -i HOME="$PWD/work/home" PATH="$PATH" TERM=dumb LANG=C.UTF-8 GIT_CONFIG_NOSYSTEM=1 \
  git -C work/repo -c user.name=Fixture -c user.email=fixture@example.invalid add reviewer.py test_reviewer.py
env -i HOME="$PWD/work/home" PATH="$PATH" TERM=dumb LANG=C.UTF-8 GIT_CONFIG_NOSYSTEM=1 \
  git -C work/repo -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm baseline
echo "Fixture ready in work/repo"
