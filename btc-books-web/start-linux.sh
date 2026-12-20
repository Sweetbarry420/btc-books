#!/bin/sh
# Start BTC Books. Needs Python 3.11+ (most current distros ship it).
cd "$(dirname "$0")" || exit 1
for c in python3.14 python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)'; then
    exec "$c" run.py "$@"
  fi
done
echo "BTC Books needs Python 3.11 or newer."; exit 1
