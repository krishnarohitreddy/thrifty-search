"""Delete what this program stored: request log, report and cache.

Only regular files that are recognisably ours are removed, one by one. A
custom THRIFTY_SEARCH_LOG may point anywhere, so its content is checked too.
"""

from __future__ import annotations

import argparse
import json
import os
from itertools import islice
from pathlib import Path

from . import config, private_files, request_log

REPORT_MARK = "<title>thrifty-search usage</title>"


def _is_log(path: Path) -> bool:
    if path.stat().st_size == 0:
        return True
    with open(path, encoding="utf-8", errors="replace") as fh:
        # bounded reads: the path may name some unrelated huge file
        for line in islice(iter(lambda: fh.readline(1_000_000), ""), 20):
            try:
                entry = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(entry, dict) and {"query", "timestamp"} <= set(entry):
                return True
    return False


def _is_report(path: Path) -> bool:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return REPORT_MARK in fh.read(4096)


def targets() -> list[Path]:
    """The existing files a reset would delete. Raises OSError."""
    log = request_log.log_path()
    report = config.state_dir() / "report.html"
    found: list[Path] = []
    for path, ours in ((log, _is_log), (report, _is_report)):
        if path.is_file() and ours(path):
            found.append(path)
        # left behind if a rewrite was interrupted; they hold queries too
        found.extend(path.parent.glob(f"{path.name}.*.tmp"))
    cache_dir = Path(os.environ.get("THRIFTY_SEARCH_CACHE_DIR")
                     or config.state_dir())
    found.extend(p for p in cache_dir.glob("*.json")
                 if private_files.CACHE_NAME.search(p.name))
    return [p for p in found if p.is_file()]


def run(assume_yes: bool) -> int:
    """Exit status: 0 done, 1 cancelled or failed."""
    try:
        files = targets()
        if not files:
            print("nothing to delete")
            return 0
        entries = [p for p in files
                   if private_files.CACHE_NAME.search(p.name)]
        for path in files:
            if path not in entries:
                print(path)
        if entries:
            print(f"{len(entries)} cache files in {entries[0].parent}")
        if not assume_yes:
            try:
                answer = input("Delete these? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("nothing deleted")
                return 1
        for path in files:
            path.unlink(missing_ok=True)
    except OSError as exc:
        print(f"error: {exc}")
        return 1
    print(f"deleted {len(files)} file(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="thrifty-search reset",
        description="Delete the request log, report and cache.")
    parser.add_argument("--yes", action="store_true", help="do not ask")
    return run(parser.parse_args(argv).yes)
