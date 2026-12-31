"""Keyless web_search on public question sets.

    python -I eval/run_public_eval.py fetch --data "$(mktemp -d)"
    python -I eval/run_public_eval.py run --data DIR --part test
    python -I eval/run_public_eval.py report --data DIR --part test

The data is downloaded as plain JSON and CSV (no dataset scripts are run) and
is not part of this repository. Licences as listed by the publishers:
SimpleQA MIT, NQ Open CC BY-SA 3.0, HotpotQA CC BY-SA 4.0, TriviaQA "unknown".

No search API is called. A run resumes where it stopped. A question during
which Wikipedia or Bing refused a request is retried after a pause, and left
out of the score if it is still refused; five of those in a row end the run.
A pass means an accepted answer appears, as whole words, in the returned
records; it does not mean a reader would pick it out.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import os
import random
import re
import statistics
import tempfile
import time
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

SEED = 20261230
TUNE, TEST = 50, 150
BLOCKS = 6  # pages of 100 rows the sample is drawn from
ROWS_URL = "https://datasets-server.huggingface.co/rows"
SIMPLEQA_URL = ("https://openaipublic.blob.core.windows.net/simple-evals/"
                "simple_qa_test_set.csv")
HF_SETS = {
    "triviaqa": ("mandarjoshi/trivia_qa", "rc.nocontext", "validation"),
    "nq_open": ("google-research-datasets/nq_open", "nq_open", "validation"),
    "hotpotqa": ("hotpotqa/hotpot_qa", "distractor", "validation"),
}
HEADERS = {"User-Agent": "eval-client"}
MONTHS = ("january february march april may june july august september "
          "october november december").split()
_MONTH = "|".join(MONTHS)


# ------------------------------------------------------------------ data ---

def _get(url: str, **params: Any) -> Any:
    import httpx

    for wait in (0, 10, 30, 60):
        time.sleep(wait)
        reply = httpx.get(url, params=params or None, headers=HEADERS,
                          timeout=60)
        if reply.status_code != 429:
            break
    reply.raise_for_status()
    return reply


def _answers(name: str, row: dict) -> list[str]:
    if name == "triviaqa":
        found = [row["answer"]["value"], *row["answer"]["aliases"]]
    elif name == "nq_open":
        found = row["answer"]
    else:
        found = [row["answer"]]
    return [str(a) for a in found if str(a).strip()]


def _sample(name: str, rng: random.Random) -> list[dict]:
    if name == "simpleqa":
        rows = list(csv.DictReader(io.StringIO(_get(SIMPLEQA_URL).text)))
        pool = [(r["problem"], [r["answer"]]) for r in rows]
    else:
        dataset, config, split = HF_SETS[name]
        where = {"dataset": dataset, "config": config, "split": split}
        total = _get(ROWS_URL, **where, offset=0,
                     length=1).json()["num_rows_total"]
        pool = []
        for start in sorted(rng.sample(range(total // 100), BLOCKS)):
            page = _get(ROWS_URL, **where, offset=start * 100,
                        length=100).json()
            pool += [(r["row"]["question"], _answers(name, r["row"]))
                     for r in page["rows"]]
            time.sleep(2)
    chosen = rng.sample(pool, TUNE + TEST)
    return [{"id": f"{name}-{i}", "dataset": name,
             "part": "tune" if i < TUNE else "test",
             "question": str(q), "answers": a}
            for i, (q, a) in enumerate(chosen)]


def fetch(data: Path) -> None:
    data.mkdir(parents=True, exist_ok=True)
    for name in ("simpleqa", *HF_SETS):
        path = data / f"{name}.json"
        if path.exists():
            continue
        rows = _sample(name, random.Random(f"{SEED}-{name}"))
        path.write_text(json.dumps(rows), encoding="utf-8")
        print(name, len(rows))


def load(data: Path, part: str) -> list[dict]:
    """The questions of one part, one set after another in turn, so that a
    run cut short has covered them evenly."""
    sets = [[q for q in json.loads(p.read_text(encoding="utf-8"))
             if q["part"] == part]
            for p in sorted(data.glob("*.json"))]
    return [q for group in zip(*sets) for q in group]


# --------------------------------------------------------------- scoring ---

def normalise(text: str) -> str:
    """SQuAD-style: case, accents, punctuation and articles removed; dates and
    thousands separators written one way."""
    text = unicodedata.normalize("NFKD", text).lower()
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)

    def date(day: str, month: str, year: str) -> str:
        return f" date{year}{MONTHS.index(month) + 1:02d}{int(day):02d} "

    text = re.sub(rf"\b(\d{{1,2}})(?:st|nd|rd|th)? ({_MONTH}),? (\d{{4}})\b",
                  lambda m: date(m[1], m[2], m[3]), text)
    text = re.sub(rf"\b({_MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?,? (\d{{4}})\b",
                  lambda m: date(m[2], m[1], m[3]), text)
    text = re.sub(r"\b(\d{4})-(\d\d)-(\d\d)\b", r" date\1\2\3 ", text)
    text = re.sub(r"(?<=\d)\.(?=\d)", "point", text)
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(w for w in text.split() if w not in ("a", "an", "the"))


def found(answers: list[str], text: str) -> bool:
    low = f" {normalise(text)} "
    return any(f" {a} " in low for a in map(normalise, answers) if a)


def unscorable(spec: dict) -> str:
    """Why presence of the answer cannot judge this question, or ""."""
    if {normalise(a) for a in spec["answers"]} & {"yes", "no"}:
        return "yes/no answer"
    if found(spec["answers"], spec["question"]):
        return "answer is in the question"
    return ""


# ------------------------------------------------------------------- run ---

class Refusals:
    """Counts the refusals of the two keyless sources."""

    def __init__(self) -> None:
        from thrifty_search import middleware as mw

        self.counts: Counter[str] = Counter()
        bing, wiki = mw.search_bing, mw._wiki_get

        def bing_counted(query: str, n: int = 6) -> list[dict]:
            results = bing(query, n)
            self.counts["bing_asked"] += 1
            self.counts["bing_empty"] += not results
            return results

        def wiki_counted(params: dict) -> Any:
            reply = wiki(params)
            self.counts["wiki_refused"] += reply.status_code == 429
            return reply

        mw.search_bing, mw._wiki_get = bing_counted, wiki_counted

    def during(self, before: Counter[str]) -> str:
        now = self.counts - before
        if now["wiki_refused"]:
            return "Wikipedia refused"
        # an empty reply is all a challenge page looks like
        if now["bing_asked"] and now["bing_empty"] == now["bing_asked"]:
            return "Bing returned nothing"
        return ""


def _reset_engines() -> None:
    from thrifty_search import middleware as mw

    mw._WIKI_DOWN_UNTIL[0] = 0.0
    mw._WIKI_FAILS[0] = 0
    for state in mw._ENGINE_STATE.values():
        state.update(fails=0, down_until=0.0)
    for path in mw.CACHE_DIR.glob("*.json"):
        path.unlink()


def _ask(spec: dict, refusals: Refusals) -> dict:
    from thrifty_search import server

    for attempt in range(3):
        before = refusals.counts.copy()
        started = time.perf_counter()
        try:
            reply = json.loads(server.web_search(spec["question"]))
        except Exception as e:  # a crash is a miss, and is reported
            logging.exception("web_search failed")
            reply = {"records": [], "notice": type(e).__name__}
        wall = time.perf_counter() - started
        refused = refusals.during(before)
        if not refused or attempt == 2:
            break
        time.sleep(30 * (attempt + 1) if "Wikipedia" in refused else 120)
        _reset_engines()
    text = "\n".join(str(r.get(k, "")) for r in reply.get("records", [])
                     for k in ("title", "snippet", "key_facts"))
    return {
        "id": spec["id"], "dataset": spec["dataset"], "part": spec["part"],
        "refused": refused, "unscorable": unscorable(spec),
        "pass": found(spec["answers"], text), "wall_s": round(wall, 2),
        "tokens": reply.get("meta", {}).get("approx_tokens", len(text) // 4),
    }


def done_rows(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return {r["id"]: r for r in rows}


def run(data: Path, part: str, limit: int | None, pace: float) -> None:
    home = Path(tempfile.mkdtemp(prefix="ts-public-"))
    config = home / "eval.toml"
    # DuckDuckGo answers a bot challenge here: do not keep asking it
    config.write_text("[fallback]\nduckduckgo = false\n")
    for name in ("SERPER_API_KEY", "BRAVE_API_KEY", "TAVILY_API_KEY",
                 "EXA_API_KEY", "OPENAI_API_KEY", "THRIFTY_SEARCH_CACHE_DIR",
                 "THRIFTY_SEARCH_LOG"):
        os.environ.pop(name, None)
    os.environ.update(THRIFTY_SEARCH_HOME=str(home),
                      THRIFTY_SEARCH_CONFIG=str(config),
                      LLM_PLANNER_MODE="rules")
    logging.basicConfig(level=logging.CRITICAL)
    from thrifty_search import middleware as mw

    mw._ROTATION_ON = False  # as server.main() serves
    refusals = Refusals()
    log = data / f"results-{part}.jsonl"
    done = done_rows(log)
    todo = [q for q in load(data, part)
            if done.get(q["id"], {"refused": True})["refused"]][:limit]
    in_a_row = 0
    for spec in todo:
        row = _ask(spec, refusals)
        with log.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
        in_a_row = in_a_row + 1 if row["refused"] else 0
        if in_a_row == 5:
            print("stopped: five refused questions in a row")
            break
        time.sleep(pace)


# ---------------------------------------------------------------- report ---

def _line(name: str, rows: list[dict]) -> str:
    refused = sum(bool(r["refused"]) for r in rows)
    skipped = sum(bool(r["unscorable"]) and not r["refused"] for r in rows)
    scored = [r for r in rows if not r["refused"] and not r["unscorable"]]
    if not scored:
        return f"{name}: nothing scored, {refused} refused"
    passed, n = sum(r["pass"] for r in scored), len(scored)
    p = passed / n
    return (f"{name}: {passed}/{n} = {100 * p:.1f}% "
            f"(+-{196 * (p * (1 - p) / n) ** 0.5:.0f}), "
            f"median tokens {statistics.median(r['tokens'] for r in scored)}, "
            f"median s {statistics.median(r['wall_s'] for r in scored)}, "
            f"left out: {refused} refused, {skipped} unscorable")


def report(data: Path, part: str) -> None:
    rows = list(done_rows(data / f"results-{part}.jsonl").values())
    for name in sorted({r["dataset"] for r in rows}):
        print(_line(name, [r for r in rows if r["dataset"] == name]))
    if rows:
        print(_line("all", rows))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["fetch", "run", "report"])
    parser.add_argument("--data", type=Path, required=True,
                        help="a directory of its own, outside the repository")
    parser.add_argument("--part", choices=["tune", "test"], default="tune")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--pace", type=float, default=2.0)
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.data)
    elif args.command == "run":
        run(args.data, args.part, args.limit, args.pace)
    else:
        report(args.data, args.part)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
