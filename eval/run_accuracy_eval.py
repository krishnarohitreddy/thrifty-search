"""Answer-found eval: web_search against a plain "search and read" baseline.

    python eval/run_accuracy_eval.py engine --questions dev --out /tmp/run1
    python eval/run_accuracy_eval.py regular --questions holdout --out /tmp/run1

Scoring is the rule of tests/run_live_tests.py. Serper replies are saved under
--serper-memo and replayed (with their original delay), so a re-run spends
credits only on queries it has not made before. Output holds third-party text:
keep it outside the repository.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import statistics
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(ROOT / "tests"))

QUESTION_FILES = {
    "dev": ROOT / "tests" / "batch_questions_1_275.json",
    "holdout": EVAL_DIR / "holdout_questions.json",
}
# the subset whose baseline token cost was recorded (docs of the earlier engine)
FAIR50 = (1, 2, 3, 16, 17, 18, 19, 20, 21, 31, 32, 33, 34, 35, 36, 46, 47, 48,
          58, 59, 60, 61, 62, 63, 64, 65, 70, 71, 80, 81, 82, 83, 84, 90, 91,
          92, 93, 94, 100, 101, 102, 110, 111, 112, 113, 116, 117, 118, 119, 120)
CREDIT_CAP = 1500
PAGE_CAP = 20_000
KEY_NAMES = ("SERPER_API_KEY", "BRAVE_API_KEY", "TAVILY_API_KEY",
             "EXA_API_KEY")


class SerperMemo:
    """Stands in for serper.post: one paid call per distinct request."""

    def __init__(self, directory: Path, post: Any) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.ledger = directory / "credits.log"
        self.post = post
        self.lock = threading.Lock()

    def spent(self) -> int:
        if not self.ledger.exists():
            return 0
        return sum(int(x) for x in self.ledger.read_text().split())

    def __call__(self, endpoint: str, body: dict, api_key: str) -> dict:
        key = json.dumps([endpoint, body], sort_keys=True)
        path = self.directory / f"{hashlib.sha256(key.encode()).hexdigest()}.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            time.sleep(saved["elapsed"])
            return saved["data"]
        with self.lock:
            if self.spent() >= CREDIT_CAP:
                raise RuntimeError("Serper credit cap reached")
            with self.ledger.open("a") as fh:
                fh.write(f"{2 if endpoint == 'shopping' else 1}\n")
        started = time.monotonic()
        data = self.post(endpoint, body, api_key)
        path.write_text(json.dumps(
            {"data": data, "elapsed": time.monotonic() - started}),
            encoding="utf-8")
        return data


class FreeMemo:
    """Record and replay the keyless sources, so that changes to how results
    are read and shaped can be compared without asking the sites again.

    Failures and empty replies are never saved. Replays are instant, so
    latency from a replayed run means nothing.
    """

    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.directory = directory
        self.live: Counter[str] = Counter()

    def _path(self, *key: Any) -> Path:
        text = json.dumps(key, sort_keys=True)
        return self.directory / f"{hashlib.sha256(text.encode()).hexdigest()}.json"

    def install(self) -> None:
        from thrifty_search import middleware as mw
        from thrifty_search import safefetch

        bing, wiki, fetch = mw.search_bing, mw._wiki_get, safefetch.fetch

        def bing_memo(query: str, n: int = 6) -> list[dict]:
            path = self._path("bing", query, n)
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8"))
            self.live["bing"] += 1
            found = bing(query, n)
            if found:
                path.write_text(json.dumps(found), encoding="utf-8")
            else:
                self.live["bing_empty"] += 1
            return found

        def wiki_memo(params: dict) -> Any:
            path = self._path("wiki", params)
            if path.exists():
                return _Saved(json.loads(path.read_text(encoding="utf-8")))
            self.live["wiki"] += 1
            reply = wiki(params)
            if reply.status_code == 200:
                path.write_text(json.dumps(reply.json()), encoding="utf-8")
            else:
                self.live[f"wiki_{reply.status_code}"] += 1
            return reply

        def fetch_memo(url: str, *args: Any, **kwargs: Any) -> Any:
            path = self._path("page", url)
            if path.exists():
                return safefetch.Page(
                    **json.loads(path.read_text(encoding="utf-8")))
            self.live["page"] += 1
            page = fetch(url, *args, **kwargs)
            if page.status == 200:
                path.write_text(json.dumps(asdict(page)), encoding="utf-8")
            else:
                self.live[f"page_{page.status}"] += 1
            return page

        mw.search_bing, mw._wiki_get, safefetch.fetch = (
            bing_memo, wiki_memo, fetch_memo)


class _Saved:
    """A saved Wikimedia reply, shaped like the response it came from."""

    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, data: Any) -> None:
        self.data = data

    def json(self) -> Any:
        return self.data

    def raise_for_status(self) -> None:
        pass


def stage_of_miss(spec: dict, seen: dict[str, list[str]]) -> str:
    """The furthest point the expected answer reached before it was lost."""
    from run_live_tests import correct

    for stage, label in (("candidates", "cut by budget or compaction"),
                         ("pages", "in page, not in records"),
                         ("results", "in search results, not kept")):
        if correct("\n".join(seen[stage]), spec):
            return label
    return "source not reached"


def _wait_out_throttle() -> None:
    from thrifty_search import middleware as mw

    time.sleep(30)
    mw._WIKI_DOWN_UNTIL[0] = 0.0
    mw._WIKI_FAILS[0] = 0
    for path in mw.CACHE_DIR.glob("*.json"):
        path.unlink()


def run_engine(questions: list[dict], pace: float,
               throttled: Callable[[], int] | None = None) -> list[dict]:
    """With `throttled` (a running count of Wikipedia refusals), a question
    that was refused is asked again after a pause, as one user would see it."""
    from run_live_tests import correct, records_text
    from thrifty_search import middleware as mw
    from thrifty_search import server

    mw._ROTATION_ON = False  # as server.main() serves
    seen: dict[str, list[str]] = {}
    fetch, search_all, enforce = (mw.fetch_extract, mw._search_all,
                                  mw._enforce_budget)

    def fetch_spy(url: str, max_chars: int = 6000) -> str:
        text = fetch(url, max_chars)
        seen["pages"].append(text)
        return text

    def search_spy(*args: Any, **kwargs: Any) -> list[dict]:
        found = search_all(*args, **kwargs)
        seen["results"].append(records_text(found))
        return found

    def budget_spy(payload: dict) -> None:
        seen["candidates"].append(records_text(payload["records"]))
        enforce(payload)

    mw.fetch_extract, mw._search_all, mw._enforce_budget = (
        fetch_spy, search_spy, budget_spy)

    rows = []
    for spec in questions:
        for attempt in range(5):
            seen.update(pages=[], results=[], candidates=[])
            refused = throttled() if throttled else 0
            started = time.perf_counter()
            try:
                reply = json.loads(server.web_search(spec["question"]))
            except Exception as e:  # a crash is a miss, and is reported
                logging.exception("web_search failed")
                reply = {"records": [], "notice": type(e).__name__}
            wall = time.perf_counter() - started
            if not throttled or throttled() == refused or attempt == 4:
                break
            _wait_out_throttle()
        records = reply.get("records", [])
        passed = correct(records_text(records), spec)
        rows.append({
            **spec, "pass": passed, "wall_s": round(wall, 2),
            "tokens": reply.get("meta", {}).get(
                "approx_tokens", mw.est_tokens(json.dumps(reply))),
            "miss": None if passed else stage_of_miss(spec, seen),
            "reply": reply,
            "seen": None if passed else dict(seen),
        })
        time.sleep(pace)
    return rows


def run_regular(questions: list[dict], pace: float) -> list[dict]:
    """One search as asked, then the top 3 pages in full."""
    from concurrent.futures import ThreadPoolExecutor

    from run_live_tests import correct
    from thrifty_search import middleware as mw
    from thrifty_search import serper

    key = os.environ["SERPER_API_KEY"]
    rows = []
    for spec in questions:
        started = time.perf_counter()
        results = serper.search_serper(spec["question"], key, n=10)
        search_text = "\n".join(
            f"{r['title']}\n{r['url']}\n{r['snippet']}" for r in results)
        urls = [r["url"] for r in results if not r.get("direct")][:3]
        with ThreadPoolExecutor(max_workers=3) as ex:
            pages = list(ex.map(lambda u: mw.fetch_extract(u, PAGE_CAP), urls))
        text = "\n".join([search_text, *pages])
        rows.append({
            **spec, "pass": correct(text, spec),
            "wall_s": round(time.perf_counter() - started, 2),
            "tokens": len(text) // 4,
            "pages_read": sum(bool(p) for p in pages),
        })
        time.sleep(pace)
    return rows


def summary(rows: list[dict]) -> dict:
    walls = sorted(r["wall_s"] for r in rows)
    passed = sum(r["pass"] for r in rows)
    return {
        "n": len(rows), "pass": passed,
        "pass_pct": round(100 * passed / len(rows), 1),
        "median_tokens": statistics.median(r["tokens"] for r in rows),
        "mean_tokens": round(statistics.mean(r["tokens"] for r in rows)),
        "median_s": statistics.median(walls),
        "p90_s": walls[int(0.9 * (len(walls) - 1))],
        "misses": dict(Counter(r["miss"] for r in rows if r.get("miss"))),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("side", choices=["engine", "regular"])
    parser.add_argument("--questions", choices=["dev", "fair50", "holdout"],
                        required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--serper-memo", type=Path, required=True)
    parser.add_argument("--free-memo", type=Path,
                        help="record and replay the keyless sources here")
    parser.add_argument("--retry-throttled", action="store_true",
                        help="needs --free-memo: repeat refused questions")
    parser.add_argument("--keyless", action="store_true",
                        help="ignore every search API key")
    parser.add_argument("--ids", help="comma-separated ids: run only these")
    parser.add_argument("--pace", type=float, default=1.0)
    args = parser.parse_args()

    os.environ["THRIFTY_SEARCH_HOME"] = tempfile.mkdtemp(prefix="ts-eval-")
    for name in ("THRIFTY_SEARCH_CACHE_DIR", "THRIFTY_SEARCH_LOG",
                 "OPENAI_API_KEY", "THRIFTY_SEARCH_CONFIG",
                 *(KEY_NAMES if args.keyless else ())):
        os.environ.pop(name, None)
    os.environ["LLM_PLANNER_MODE"] = "rules"
    logging.basicConfig(level=logging.ERROR)

    from thrifty_search import serper

    memo = SerperMemo(args.serper_memo, serper.post)
    serper.post = memo
    free = None
    if args.free_memo:
        free = FreeMemo(args.free_memo)
        free.install()

    source = "dev" if args.questions == "fair50" else args.questions
    questions = json.loads(QUESTION_FILES[source].read_text(encoding="utf-8"))
    if args.questions == "fair50":
        questions = [q for q in questions if q["id"] in FAIR50]
    if args.ids:
        wanted = {int(x) for x in args.ids.split(",")}
        questions = [q for q in questions if q["id"] in wanted]

    before = memo.spent()
    if args.side == "regular":
        rows = run_regular(questions, args.pace)
    else:
        rows = run_engine(
            questions, args.pace,
            (lambda: free.live["wiki_429"])
            if free and args.retry_throttled else None)
    report = {**summary(rows), "credits_this_run": memo.spent() - before,
              "credits_total": memo.spent()}
    if free:
        report["live_requests"] = dict(free.live)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"{args.side}-{args.questions}.json").write_text(
        json.dumps({"summary": report, "rows": rows}, indent=1),
        encoding="utf-8")
    print(args.side, args.questions, json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
