"""Automatic cleanup, run by the server on a background thread.

It runs at startup and then hourly, so no search waits for it and nothing
needs a command or a cron job.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from . import config, localdata, log_retention, private_files, request_log

INTERVAL_S = 3600
# expired entries are still used when a live search fails, so keep them a while
DEFAULT_CACHE_MAX_DAYS = 7
DEFAULT_CACHE_MAX_MB = 100

logger = logging.getLogger(__name__)


def cache_max_days() -> int:
    return log_retention.setting("THRIFTY_SEARCH_CACHE_MAX_DAYS",
                                 DEFAULT_CACHE_MAX_DAYS)


def cache_max_bytes() -> int:
    return log_retention.setting("THRIFTY_SEARCH_CACHE_MAX_MB",
                                 DEFAULT_CACHE_MAX_MB) * 1_000_000


def clean_cache(cache_dir: Path, longest_ttl_s: float = 0) -> None:
    """Delete our cache entries that are too old, then the oldest ones over
    the size cap. Entries are never dropped for age while still fresh."""
    cutoff = time.time() - max(cache_max_days() * 86_400, longest_ttl_s)
    kept: list[tuple[float, int, Path]] = []
    for path in cache_dir.glob("*.json"):
        if not private_files.CACHE_NAME.search(path.name):
            continue
        try:
            if path.is_symlink() or not path.is_file():
                continue
            info = path.stat()
            if info.st_mtime < cutoff:
                path.unlink()
            else:
                kept.append((info.st_mtime, info.st_size, path))
        except FileNotFoundError:
            continue  # another server got there first
    total = sum(size for _, size, _ in kept)
    limit = cache_max_bytes()
    for _, size, path in sorted(kept):
        if total <= limit:
            break
        path.unlink(missing_ok=True)
        total -= size


def expire_report(report: Path) -> None:
    """Delete an old report: it still shows queries the log has dropped."""
    cutoff = time.time() - log_retention.max_days() * 86_400
    try:
        if (not report.is_symlink() and report.is_file()
                and report.stat().st_mtime < cutoff
                and localdata.is_report(report)):
            report.unlink()
    except FileNotFoundError:
        pass  # another server got there first


def run_once(cache_dir: Path, longest_ttl_s: float = 0) -> None:
    """One cleanup pass. Never raises."""
    try:
        log = request_log.log_path()
        report = config.state_dir() / "report.html"
        # files written by earlier versions were readable by other accounts
        private_files.tighten_cache(cache_dir)
        private_files.tighten_file(log)
        private_files.tighten_file(report)
        log_retention.trim(log)
        expire_report(report)
        clean_cache(cache_dir, longest_ttl_s)
    except Exception:  # a background thread has no caller to raise to
        logger.warning("cleanup failed", exc_info=True)


def start(cache_dir: Path, longest_ttl_s: float = 0) -> threading.Thread:
    def loop() -> None:
        while True:
            run_once(cache_dir, longest_ttl_s)
            time.sleep(INTERVAL_S)

    thread = threading.Thread(target=loop, name="housekeeping", daemon=True)
    thread.start()
    return thread
