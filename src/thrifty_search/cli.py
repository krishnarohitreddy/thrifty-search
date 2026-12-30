"""The `thrifty-search` command.

Each branch imports only what it needs: `uninstall` must not load (or create
the state directory of) the server it is removing.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

HELP = """usage: thrifty-search [command]

Without a command, runs the MCP server over stdio (your MCP client does this).

commands:
  report      open the usage report
  reset       delete the request log, report and cache
  uninstall   undo ./setup.sh
"""


def _uninstall(argv: list[str]) -> int:
    from . import installer

    parser = argparse.ArgumentParser(prog="thrifty-search uninstall",
                                     description="Undo ./setup.sh.")
    parser.add_argument("--yes", action="store_true", help="do not ask")
    parser.add_argument("--dry-run", action="store_true",
                        help="only show what would change")
    parser.parse_args(argv)  # for --help and unknown options
    return installer.main(["--uninstall", *argv])


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else ""
    if command in ("-h", "--help"):
        print(HELP, end="")
        return 0
    if command == "report":
        from . import report
        return report.main(args[1:])
    if command == "reset":
        from . import reset
        return reset.main(args[1:])
    if command == "uninstall":
        return _uninstall(args[1:])
    if command and not command.startswith("-"):
        print(f"error: unknown command: {command}\n\n{HELP}", end="",
              file=sys.stderr)
        return 2
    from . import server
    server.main(args)
    return 0
