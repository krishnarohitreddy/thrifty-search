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
  feedback    review a report and file it as a public GitHub issue
  install-browser
              download Chromium for read_page (needs the 'browser' extra)
  log-reply   log the final answer of a Claude Code turn (run by its Stop
              hook, which ./setup.sh adds)
  uninstall   undo ./setup.sh and delete the local search history

options:
  --version   show the version
"""


def _uninstall(argv: list[str]) -> int:
    from . import installer

    parser = argparse.ArgumentParser(prog="thrifty-search uninstall",
                                     description="Undo ./setup.sh and delete the "
                                     "local search history.")
    parser.add_argument("--yes", action="store_true", help="do not ask")
    parser.add_argument("--dry-run", action="store_true",
                        help="only show what would change")
    parser.parse_args(argv)  # for --help and unknown options
    return installer.main(["--uninstall", *argv])


def _install_browser() -> int:
    import os
    import subprocess
    from importlib.util import find_spec

    from . import localdata

    if find_spec("playwright") is None:
        print("error: Playwright is not installed; install the 'browser' extra "
              "first", file=sys.stderr)
        return 1
    return subprocess.run(
        [sys.executable, "-m", "playwright", "install", "--only-shell",
         "chromium"], check=False,
        env={**os.environ,
             "PLAYWRIGHT_BROWSERS_PATH": str(localdata.browsers_dir())},
    ).returncode


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else ""
    if command in ("-h", "--help"):
        print(HELP, end="")
        return 0
    if command == "--version":
        from . import __version__
        print(f"thrifty-search {__version__}")
        return 0
    if command == "report":
        from . import report
        return report.main(args[1:])
    if command == "feedback":
        from . import feedback
        return feedback.main(args[1:])
    if command == "uninstall":
        return _uninstall(args[1:])
    if command == "log-reply":
        from . import replies
        return replies.main(args[1:])
    if command == "install-browser":
        return _install_browser()
    if command and not command.startswith("-"):
        print(f"error: unknown command: {command}\n\n{HELP}", end="",
              file=sys.stderr)
        return 2
    from . import server
    server.main(args)
    return 0
