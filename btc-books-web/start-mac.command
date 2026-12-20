#!/bin/bash
# Double-click to start BTC Books (first time: right-click > Open). Needs Python 3.11+.
cd "$(dirname "$0")"
PY=""
for c in python3.14 python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "BTC Books needs Python 3.11 or newer. Install it from https://www.python.org/downloads/macos/ and try again."
  read -n 1 -s -r -p "Press any key to close."; exit 1
fi
exec "$PY" run.py "$@"
