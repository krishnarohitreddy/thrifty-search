"""Web-search benchmark: median tokens and found rate, engine vs baseline.

    ./benchmark.sh                          # 50 questions, with whatever keys you have
    ./benchmark.sh --keyless                # ignore search keys, spend nothing
    ./benchmark.sh --questions holdout      # 60 questions the engine was not tuned on

See docs/benchmarks.md.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import statistics
import tempfile
import time
from pathlib import Path

import benchmark_common as common
import run_accuracy_eval as accuracy

SIDES = {"engine": "Thrifty Search", "regular": "Regular search"}


def load_questions(name: str, limit: int | None = None) -> list[dict]:
    """The named question set, cut to `limit` when given."""
    source = "dev" if name == "fair50" else name
    questions = json.loads(
        accuracy.QUESTION_FILES[source].read_text(encoding="utf-8"))
    if name == "fair50":
        questions = [q for q in questions if q["id"] in accuracy.FAIR50]
    return questions[:limit]


def run_baseline(questions: list[dict], pace: float) -> list[dict]:
    """One row per question for the search-and-read baseline."""
    from run_live_tests import correct

    rows = []
    for spec in questions:
        try:
            text, pages = common.regular_search(spec["question"])
        except Exception as e:  # a failed search is a miss, and is reported
            logging.error("baseline search failed: %s", type(e).__name__)
            text, pages = "", 0
        rows.append({"id": spec["id"], "pass": correct(text, spec),
                     "tokens": len(text) // 4, "pages_read": pages})
        time.sleep(pace)
    return rows


def table(results: dict[str, list[dict]]) -> str:
    """The results as a Markdown table, followed by the ids missed."""
    lines = ["| | Found | Found rate | Median tokens |", "|---|---|---|---|"]
    for side, rows in results.items():
        found = sum(r["pass"] for r in rows)
        tokens = statistics.median(r["tokens"] for r in rows)
        lines.append(f"| {SIDES[side]} | {found}/{len(rows)} | "
                     f"{100 * found / len(rows):.1f}% | {tokens:,.0f} |")
    for side, rows in results.items():
        missed = ", ".join(str(r["id"]) for r in rows if not r["pass"])
        lines.append(f"\n{SIDES[side]} missed ids: {missed or 'none'}")
    return "\n".join(lines)


def main() -> int:
    """Run both sides and print the table."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--questions", choices=["fair50", "holdout", "dev"],
                        default="fair50")
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--keyless", action="store_true",
                        help="ignore every search API key")
    parser.add_argument("--max-credits", type=int, default=300,
                        help="stop calling Serper after this many credits")
    parser.add_argument("--pace", type=float, default=1.0,
                        help="seconds to wait between questions")
    parser.add_argument("--out", type=Path,
                        help="also save per-question rows (holds third-party "
                        "text: keep it out of the repository)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)

    with tempfile.TemporaryDirectory(prefix="ts-bench-") as state:
        common.isolate(state, args.keyless)
        from thrifty_search import serper

        accuracy.CREDIT_CAP = args.max_credits
        memo = accuracy.SerperMemo(Path(state) / "serper", serper.post)
        serper.post = memo
        questions = load_questions(args.questions, args.limit)
        keyed = bool(os.environ.get("SERPER_API_KEY"))
        print(f"{len(questions)} questions ({args.questions}); baseline: "
              f"{'Serper (Google)' if keyed else 'Bing'} search + top 3 pages")
        if not keyed:
            print("No SERPER_API_KEY: both sides use free sources, so expect "
                  "lower found rates, results that vary with throttling, and "
                  "no Google results. Not comparable with keyed runs.")
        print("Running Thrifty Search ...", flush=True)
        engine = accuracy.run_engine(questions, args.pace)
        for row in engine:
            reply = json.dumps(row["reply"], separators=(",", ":"),
                               ensure_ascii=False)
            row["tokens"] = len(reply) // 4
        print("Running the baseline ...", flush=True)
        results = {"engine": engine,
                   "regular": run_baseline(questions, args.pace)}
        print("\n" + table(results))
        print(f"\nSerper credits used: {memo.spent()}")
        if memo.spent() >= args.max_credits:
            print("The credit cap was reached: these figures are incomplete.")
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
