#!/usr/bin/env bash
# A fast edit loop for `tt ui`: the demo backend (fake data, fake `gh`, nothing of
# yours is read or written, see README.md) on a port of its own, restarted
# whenever a Python file under src/ changes, and the Vite dev server in front of
# it so a change to the web client shows up in the page without a build, a
# restart or a reload.
#
#   tools/ui-demo/dev.sh [--deep N] [--dir DIR]
#
# Open http://127.0.0.1:5173 (Vite). The live `tt ui` service is not touched.
# DIR (default /tmp/tt-ui-dev) keeps the demo data between restarts; remove it to
# start from fresh data.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo_root="$(cd "$here/../.." && pwd)"
api_port=8771
dir=/tmp/tt-ui-dev
extra=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dir) dir="$2"; shift 2 ;;
    --deep) extra+=(--deep "$2"); shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

vite_pid=""
cleanup() {
  trap - EXIT INT TERM
  [[ -n "$vite_pid" ]] && kill "$vite_pid" 2>/dev/null
  exit 0
}
trap cleanup EXIT INT TERM

echo "API (demo data): http://127.0.0.1:$api_port   web (hot reload): http://127.0.0.1:5173"
(cd "$repo_root/web" && TT_UI_PORT=$api_port exec pnpm dev) &
vite_pid=$!

# The backend, re-run on every change of the Python sources (the web client is
# not built: Vite serves it). In the foreground: a script started in the
# background ignores the interrupt watchfiles sends to stop it.
cd "$repo_root"
uv run --with watchfiles watchfiles --filter python \
  "$here/run.sh --no-build --port $api_port --dir $dir ${extra[*]:-}" src
