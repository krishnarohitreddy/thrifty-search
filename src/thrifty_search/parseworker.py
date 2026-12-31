"""
Parse one page in a process of its own: `python -m thrifty_search.parseworker`.

Page markup is untrusted and can make a parser take minutes. A thread cannot be
stopped, so readpage runs this and kills it at its deadline.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict

from . import readpage


def main() -> None:
    job = json.load(sys.stdin)
    out = sys.stdout
    sys.stdout = sys.stderr  # nothing else may write to the reply
    json.dump(asdict(readpage.parse_here(**job)), out)


if __name__ == "__main__":
    main()
