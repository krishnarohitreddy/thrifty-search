#!/bin/sh
# Install or update thrifty-search and use it for web search in Claude Code.
# See ./setup.sh --help. Undo with: thrifty-search uninstall
set -eu
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
    echo "error: python3 was not found. Install Python 3.11 or newer." >&2
    exit 1
fi
PYTHONPATH="$PWD/src" exec python3 -m thrifty_search.installer "$@"
