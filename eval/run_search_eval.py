"""Search eval: a seeded sample of 50 questions with expected strings.

    python eval/run_search_eval.py --label first

The sample is kept in search_questions.json and is drawn again, identically,
if that file is missing. It runs through tests/run_live_tests.py with a
fresh cache. API keys in your environment are used and cost money.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
SOURCE = ROOT / "tests" / "live_questions_100.json"
SAMPLE = EVAL_DIR / "search_questions.json"
SEED = 20261229
SIZE = 50


def write_sample() -> None:
    """Draw the fixed sample unless it is already on disk."""
    if SAMPLE.exists():
        return
    questions = json.loads(SOURCE.read_text(encoding="utf-8"))
    eligible = [q for q in questions if q.get("expect_all") or q.get("expect_any")]
    chosen = sorted(random.Random(SEED).sample(eligible, SIZE), key=lambda q: q["id"])
    SAMPLE.write_text(json.dumps(chosen, indent=1) + "\n", encoding="utf-8")


def main() -> int:
    """Run the sample through the live test runner."""
    parser = argparse.ArgumentParser(description="Run the 50-question search eval.")
    parser.add_argument("--label", help="names the output files; never overwritten")
    parser.add_argument("--sample-only", action="store_true", help="no searches")
    args = parser.parse_args()
    write_sample()
    if args.sample_only:
        return 0
    if not args.label:
        parser.error("--label is required")
    with tempfile.TemporaryDirectory() as cache:
        command = [
            sys.executable,
            str(ROOT / "tests" / "run_live_tests.py"),
            "--questions",
            str(SAMPLE),
            "--results-dir",
            str(EVAL_DIR),
            "--out-prefix",
            f"search-{args.label}",
        ]
        env = {**os.environ, "THRIFTY_SEARCH_CACHE_DIR": cache}
        return subprocess.run(command, env=env, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
