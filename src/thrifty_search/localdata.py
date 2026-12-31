"""The files this program stores, and deleting them on uninstall.

Standard library only and no imports from this package: `./setup.sh
--uninstall` runs on the system Python, which may be too old for the rest.

The configured paths may point into shared folders, so only regular files that
are recognisably ours are listed. Symlinks are never followed or removed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Mapping
from itertools import islice
from pathlib import Path

REPORT_MARK = "<title>thrifty-search usage</title>"
# every kind the server caches; a test keeps this in step with its TTL table
CACHE_KINDS = ("q", "sq", "q2", "pq", "shop", "wx", "news", "fx", "ver", "vt",
               "vtlive", "teams", "page")
CACHE_NAME = re.compile(rf"^(?:{'|'.join(CACHE_KINDS)})_[0-9a-f]{{24}}\.json$")


def _default_dir() -> Path:
    return Path.home() / ".cache" / "thrifty-search"


def browsers_dir() -> Path:
    """Where our own copy of Chromium goes. It is not Playwright's shared
    cache, so uninstall can delete it without affecting anything else."""
    base = os.environ.get("XDG_DATA_HOME")
    # a relative one is ignored, as the XDG specification says
    root = (Path(base) if base and Path(base).is_absolute()
            else Path.home() / ".local" / "share")
    return root / "thrifty-search" / "browsers"


# what `playwright install` creates
_BROWSER_ENTRY = re.compile(r"^(?:chromium|ffmpeg|\.links)")


def recorded_browsers_dir(recorded: object) -> Path:
    """Where setup put the browser: what it recorded, if that looks right."""
    if isinstance(recorded, str):
        path = Path(recorded)
        if path.is_absolute() and path.parts[-2:] == ("thrifty-search",
                                                      "browsers"):
            return path
    return browsers_dir()


def find_browser(directory: Path) -> list[Path]:
    """The downloaded browser files that are ours to delete."""
    if directory.is_symlink() or not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir()
                  if _BROWSER_ENTRY.match(p.name) and not p.is_symlink())


def delete_browser(entries: list[Path], directory: Path) -> None:
    for path in entries:
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    for emptied in (directory, directory.parent):
        try:
            emptied.rmdir()
        except OSError:
            pass  # absent or not empty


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


def is_report(path: Path) -> bool:
    """Whether the file at `path` is a usage report we wrote."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        return REPORT_MARK in fh.read(4096)


def _listing(directory: Path) -> list[Path]:
    # the predecessor's directory is never ours, however it was reached
    legacy = (Path.home() / ".cache" / "llm-search-local").resolve()
    if not directory.is_dir() or directory.resolve().is_relative_to(legacy):
        return []
    return sorted(directory.iterdir())


def _temporary(name: str) -> re.Pattern[str]:
    """What an interrupted rewrite of `name` leaves behind."""
    return re.compile(re.escape(name) + r"\.[a-z0-9_]{8}\.tmp")


def find(env: Mapping[str, str]) -> tuple[list[Path], list[Path]]:
    """Our log, report and cache files as configured by `env`, and any
    symlinks in their places, which are left alone. Raises OSError."""
    home = env.get("THRIFTY_SEARCH_HOME")
    state = Path(home).expanduser() if home else _default_dir()
    log = Path(env.get("THRIFTY_SEARCH_LOG") or state / "requests.jsonl")
    cache = Path(env.get("THRIFTY_SEARCH_CACHE_DIR") or state)

    files: set[Path] = set()
    links: set[Path] = set()
    for main, ours in ((log, _is_log), (state / "report.html", is_report)):
        temporary = _temporary(main.name)
        for path in _listing(main.parent):
            if path.name == main.name:
                if path.is_symlink():
                    links.add(path)
                elif path.is_file() and ours(path):
                    files.add(path)
            elif path.is_symlink() or not path.is_file():
                continue
            elif (temporary.fullmatch(path.name)
                  or (path.name == f"{log.name}.lock"
                      and path.stat().st_size == 0)):
                files.add(path)
    for path in _listing(cache):
        if CACHE_NAME.match(path.name):
            if path.is_symlink():
                links.add(path)
            elif path.is_file():
                files.add(path)
    # downloaded blocklists
    lists = state / "blocklists"
    ours = re.compile(r"(?:phishing\.txt|urlhaus\.txt|meta\.json)"
                      r"(?:\.[a-z0-9_]{8}\.tmp)?")
    if not lists.is_symlink():
        for path in _listing(lists):
            if ours.fullmatch(path.name):
                if path.is_symlink():
                    links.add(path)
                elif path.is_file():
                    files.add(path)
    return sorted(files), sorted(links)


def delete(files: list[Path]) -> None:
    """Delete `files`, then our default directory if that left it empty."""
    for path in files:
        path.unlink(missing_ok=True)
    for folder in {p.parent for p in files if p.parent.name == "blocklists"}:
        try:
            folder.rmdir()
        except OSError:
            pass  # not empty
    try:
        _default_dir().rmdir()
    except OSError:
        pass  # absent, not empty or a symlink
