"""Product-search benchmark: product_search against "search and read".

    python eval/run_product_benchmark.py --work DIR

Needs SERPER_API_KEY. Per question: product_search is asked once; the same
words go to one web search whose top 3 pages are read; and the first price
product_search gave is looked up on the seller's own page (obeying
robots.txt). DIR keeps Serper replies and rows, so a re-run spends nothing on
what it already asked. It holds third-party text: keep it out of the
repository. See docs/benchmarks.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import statistics
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import benchmark_common as common
import run_accuracy_eval as accuracy

QUESTIONS = common.ROOT / "eval" / "product_questions.json"
PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?")
# seller names whose site is not simply <name>.com
DOMAINS = {"bhphotovideoaudio": "bhphotovideo.com", "bhphoto": "bhphotovideo.com",
           "bh": "bhphotovideo.com", "thehomedepot": "homedepot.com",
           "microcenter": "microcenter.com", "googlestore": "store.google.com",
           "dickssportinggoods": "dickssportinggoods.com"}


USED = ("refurbished", "renewed", "preowned", "openbox")


def squash(text: str) -> str:
    """Lower case without spaces or punctuation, keeping "+" and inch marks."""
    return re.sub(r'[^a-z0-9+"]', "", text.lower())


def right_product(title: str, spec: dict) -> bool:
    """Whether a listing title is what was asked for, by the committed words."""
    flat = squash(title)
    if not all(any(squash(a) in flat for a in word.split("/"))
               for word in spec["must"]):
        return False
    return not any(squash(word) in flat for word in (*spec["not"], *USED))


def price_of(value: Any) -> float | None:
    """A dollar amount from a number or a "$1,299.00" string."""
    if isinstance(value, (int, float)):
        return float(value)
    found = PRICE.search(str(value or ""))
    if not found:
        return None
    return float(found[1].replace(",", "") + (found[2] or ""))


def engine_pick(reply: dict) -> dict | None:
    """The first priced answer in a product_search reply."""
    picks = reply.get("picks") or []
    return picks[0] if picks else reply.get("pick")


def pick_is_right(pick: dict, spec: dict) -> bool:
    """Right product and, for a budget question, within the budget."""
    cap = spec.get("max_price")
    price = price_of(pick.get("price"))
    within = cap is None or (price is not None and price <= cap)
    return within and right_product(pick.get("title", ""), spec)


def mentions_price(text: str, spec: dict) -> bool:
    """Whether the baseline's text shows a dollar price beside the product."""
    for found in PRICE.finditer(text):
        around = text[max(0, found.start() - 140):found.end() + 60]
        price = price_of(found[0])
        cap = spec.get("max_price")
        if (cap is None or (price or 0) <= cap) and right_product(around, spec):
            return True
    return False


def seller_domain(seller: str) -> str:
    """The web address a trusted seller's name most likely stands for."""
    key = re.sub(r"[^a-z0-9]", "", re.sub(r"\.com\b", "", seller.lower()))
    return DOMAINS.get(key, f"{key}.com")


def judge_page(page: dict, pick: dict, spec: dict) -> tuple[str, float | None]:
    """("match" | "differs" | "unverified: why", the page's price)."""
    if page.get("status") != "ok":
        return f"unverified: page {page.get('status')}", None
    products = page.get("products") or []
    named = [p for p in products if right_product(p.get("name", ""), spec)]
    if not named and len(products) == 1 \
            and right_product(page.get("title", ""), spec):
        named = products
    prices = [v for p in named if (v := price_of(p.get("price"))) is not None]
    if not prices:
        return "unverified: no price for this product on the page", None
    wanted = price_of(pick.get("price")) or 0.0
    closest = min(prices, key=lambda v: abs(v - wanted))
    return ("match" if abs(closest - wanted) < 0.011 else "differs"), closest


def verify(pick: dict, spec: dict) -> dict:
    """Find the pick on the seller's own site and compare the price there."""
    from thrifty_search import readpage, serper

    domain = seller_domain(pick.get("seller", ""))
    title = pick.get("title", "")
    results = serper.search_serper(f"{title} site:{domain}",
                                   os.environ["SERPER_API_KEY"], n=5)
    urls = [r["url"] for r in results
            if (urlparse(r["url"]).hostname or "").endswith(domain)
            and not any(word in squash(r["url"]) for word in USED)]
    verdict: tuple[str, float | None, str] = (
        "unverified: no page found on the seller's site", None, "")
    for url in urls[:2]:
        page = readpage.read(url, f"price of {title}", 3000)
        status, price = judge_page(page, pick, spec)
        verdict = (status, price, url)
        if not status.startswith("unverified"):
            break
    return dict(zip(("verdict", "page_price", "page_url"), verdict))


def run_question(spec: dict) -> dict:
    """Both sides, and the price check, for one question."""
    from thrifty_search import server

    raw = server.product_search(spec["query"])
    reply = json.loads(raw)
    pick = engine_pick(reply)
    text, pages = common.regular_search(spec["query"])
    row = {
        "id": spec["id"], "kind": spec["kind"], "query": spec["query"],
        "engine_found": pick is not None,
        "engine_right": bool(pick) and pick_is_right(pick, spec),
        "engine_tokens": len(raw) // 4,
        "pick": pick, "refusal": reply.get("refusal"),
        "fallback": reply.get("serper_error"),
        "baseline_found": mentions_price(text, spec),
        "baseline_tokens": len(text) // 4, "baseline_pages": pages,
        "verdict": None,
    }
    if pick:
        row.update(verify(pick, spec))
    return row


def summary(rows: list[dict]) -> str:
    """The results table as Markdown."""
    n = len(rows)
    found = [r for r in rows if r["engine_found"]]
    verdicts = Counter((r["verdict"] or "").split(":")[0] for r in found)
    right = sum(r["engine_right"] for r in rows)
    checked = verdicts["match"] + verdicts["differs"]
    median = {side: statistics.median(r[f"{side}_tokens"] for r in rows)
              for side in ("engine", "baseline")}
    return "\n".join([
        f"| Product search, {n} questions | Thrifty Search | Regular search |",
        "|---|---|---|",
        f"| A price was found | {len(found)}/{n} | "
        f"{sum(r['baseline_found'] for r in rows)}/{n} |",
        f"| Right product (title check) | {right}/{len(found)} found | n/a |",
        f"| Price matches the seller's page | {verdicts['match']}/{checked} "
        f"checked; {verdicts['unverified']} unverified | n/a |",
        f"| Median tokens | {median['engine']:,.0f} | "
        f"{median['baseline']:,.0f} |",
    ])


def misses(rows: list[dict]) -> str:
    """One line for every question product_search did not fully get right."""
    lines = []
    for r in rows:
        if not r["engine_found"]:
            why = "no price (refused)"
        elif not r["engine_right"]:
            why = f"wrong product: {r['pick'].get('title', '')}"
        elif r["verdict"] == "differs":
            why = (f"price differs: said ${price_of(r['pick']['price']):,.2f}, "
                   f"page ${r['page_price']:,.2f}")
        else:
            continue
        lines.append(f"- {r['id']}. {r['query']}: {why}")
    return "\n".join(lines) or "none"


def main() -> int:
    """Run the questions, save the rows, print the table and the misses."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work", type=Path, required=True,
                        help="directory outside the repository")
    parser.add_argument("--max-credits", type=int, default=300)
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--rescore", action="store_true",
                        help="judge saved rows again; no requests")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))[:args.limit]
    saved = args.work / "rows.json"
    done = (json.loads(saved.read_text(encoding="utf-8"))
            if saved.exists() else {})

    if not args.rescore:
        if not os.environ.get("SERPER_API_KEY"):
            parser.error("SERPER_API_KEY is needed")
        args.work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="ts-bench-") as state:
            common.isolate(state)
            from thrifty_search import price_check, serper

            accuracy.CREDIT_CAP = args.max_credits
            memo = accuracy.SerperMemo(args.work / "serper", serper.post)
            serper.post = memo
            price_check.fetch_shopping = _counted(
                price_check.fetch_shopping, memo)
            for spec in questions:
                if str(spec["id"]) in done:
                    continue
                if memo.spent() + 4 > args.max_credits:
                    print("Stopping at the credit cap.")
                    break
                done[str(spec["id"])] = run_question(spec)
                saved.write_text(json.dumps(done, indent=1), encoding="utf-8")
                print(spec["id"], done[str(spec["id"])]["verdict"], flush=True)
            print(f"Serper credits used in {args.work}: {memo.spent()}")

    rows = []
    for spec in questions:
        if row := done.get(str(spec["id"])):
            pick = row["pick"]
            row["engine_right"] = bool(pick) and pick_is_right(pick, spec)
            rows.append(row)
    if not rows:
        parser.error("no rows to report")
    print(summary(rows) + "\n\nMisses:\n" + misses(rows))
    return 0


def _counted(fetch: Any, memo: Any) -> Any:
    """Count Shopping requests (2 credits), which do not go through serper.post,
    and keep each reply so it is paid for once."""
    def fetch_counted(query: str) -> tuple[dict, bool]:
        path = memo.directory / f"shopping-{_name(query)}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8")), False
        with memo.lock:
            if memo.spent() + 2 > accuracy.CREDIT_CAP:
                raise RuntimeError("Serper credit cap reached")
            with memo.ledger.open("a") as fh:
                fh.write("2\n")
        data, cached = fetch(query)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data, cached
    return fetch_counted


def _name(query: str) -> str:
    return hashlib.sha256(query.encode()).hexdigest()[:24]


if __name__ == "__main__":
    raise SystemExit(main())
