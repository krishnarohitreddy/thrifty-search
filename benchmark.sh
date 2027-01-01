#!/bin/sh
# Web-search benchmark from a fresh clone: ./benchmark.sh [--keyless] ...
# Installs into ./.venv on first run (needs Python 3.11+ and PyPI access).
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
        { echo "Python 3.11 or newer is needed." >&2; exit 1; }
    python3 -m venv .venv
fi
.venv/bin/python -c 'import thrifty_search' 2>/dev/null ||
    .venv/bin/python -m pip install --quiet -e .
exec .venv/bin/python eval/run_benchmark.py "$@"
