"""Owner-only permissions for what the server keeps on disk.

Queries are stored in plain text, so other accounts on the machine must not
be able to read them. Tightening is best effort: a failure is logged and
never stops a search. Only regular files and directories owned by this user
are changed, which leaves /dev/null and shared directories alone.
"""

from __future__ import annotations

import logging
import os
import re
import stat
from pathlib import Path

from . import config

DIR_MODE = 0o700
FILE_MODE = 0o600
CACHE_NAME = re.compile(r"_[0-9a-f]{24}\.json$")

logger = logging.getLogger(__name__)


def _restrict(target: Path | int, info: os.stat_result, mode: int) -> None:
    if not hasattr(os, "getuid") or info.st_uid != os.getuid():
        return
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(target, mode)


def tighten_file(path: Path) -> None:
    """Make an existing regular file of ours readable by its owner only."""
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            _restrict(path, info, FILE_MODE)
    except FileNotFoundError:
        return
    except OSError as exc:
        logger.warning("could not restrict a file: %s", exc)


def ensure_dir(path: Path) -> None:
    """Create `path` owner-only. An existing directory is tightened only if it
    is the state directory, and never if it contains the home directory.

    Raises OSError if the directory cannot be created.
    """
    try:
        path.mkdir(mode=DIR_MODE, parents=True)
        return
    except FileExistsError:
        if not path.is_dir():
            raise
    try:
        resolved = path.resolve()
        if (resolved == config.state_dir().resolve()
                and not Path.home().resolve().is_relative_to(resolved)):
            _restrict(resolved, resolved.stat(), DIR_MODE)
    except (OSError, RuntimeError) as exc:
        logger.warning("could not restrict the state directory: %s", exc)


def opener(path: str, flags: int) -> int:
    """`open(..., opener=opener)`: create as 0600, tighten an existing file."""
    fd = os.open(path, flags, FILE_MODE)
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode):
            _restrict(fd, info, FILE_MODE)
    except OSError as exc:
        logger.warning("could not restrict a file: %s", exc)
    return fd


def tighten_cache(cache_dir: Path) -> None:
    """Tighten cache entries written by earlier versions."""
    try:
        for path in cache_dir.glob("*.json"):
            if CACHE_NAME.search(path.name):
                tighten_file(path)
    except OSError as exc:
        logger.warning("could not list the cache: %s", exc)
