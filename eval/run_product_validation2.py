"""Product-search price validation, v2: check each price on its own listing.

    python eval/run_product_validation2.py --work DIR [--limit N]

Why this exists: the checker in run_product_benchmark.py never visited the
listing a price came from. It guessed the seller's domain, searched again,
read whatever page came back, and compared the claim against the price on
that page CLOSEST to it. Only 5 of 31 prices could be checked that way.

This script instead:
  * takes the pick product_search returned, with the listing URL the pick
    itself carries;
  * fetches THAT page and extracts every priced offer on it, each tied to
    its own seller;
  * compares the claim against the offer from the pick's seller -- never
    the closest price on the page. If that seller shows several different
    prices, the question is unverifiable (ambiguous), not a match;
  * records variant (size/capacity) and condition (new/refurbished/used)
    on both sides. "match" requires the same variant AND the same
    condition AND an equal price; condition and variant mismatches are
    reported as their own verdicts;
  * gives every unverifiable price a specific reason.

Runs keyless when SERPER_API_KEY is unset (Bing Shopping path; category
questions refuse there, by design) and spends 0 Serper credits. With a key
it exercises the Google Shopping path instead; Google's own listing pages
are not readable from every environment, so keyed picks are checked
against their own offer record in the Serper response behind the pick's
URL (see verify_feed) and the report labels them feed-verified, a weaker
claim than page-verified. The mode is printed and saved with the rows.
Rows are saved per question, so a re-run resumes.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import benchmark_common as common

QUESTIONS = common.ROOT / "eval" / "product_questions.json"
PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}

CONDITION_WORDS = (
    ("refurbished", "refurbished"), ("renewed", "refurbished"),
    ("pre-owned", "used"), ("preowned", "used"), ("used", "used"),
    ("open box", "open-box"), ("open-box", "open-box"),
)
VARIANT = re.compile(
    r"(\d+(?:\.\d+)?)[-\s]?(gb|tb|mah|mm|inch|in\b|oz|quart|qt|pack)", re.I)
K_MAH = re.compile(r"(\d+(?:\.\d+)?)\s?k\b", re.I)


def price_of(value: Any) -> float | None:
    """A dollar amount from a number or a "$1,299.00" string."""
    if isinstance(value, (int, float)):
        return float(value)
    found = PRICE.search(str(value or ""))
    if not found:
        return None
    return float(found[1].replace(",", "") + (found[2] or ""))


def squash(text: str) -> str:
    """Lower case without spaces or punctuation."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def seller_key(name: str) -> str:
    """Seller names compared loosely: 'Amazon.com' ~ 'Amazon'."""
    key = squash(name)
    return key[:-3] if key.endswith("com") else key


def condition_of(text: str) -> str:
    """The condition a title or offer block states; 'new' when unmarked.

    Shopping feeds list new offers unmarked, so absence of a used/refurb
    marker is recorded as new -- and said so in the report."""
    low = (text or "").lower()
    for word, label in CONDITION_WORDS:
        if word in low:
            return label
    return "new"


def variants_of(text: str) -> set[str]:
    """Size/capacity tokens in a text, normalised ('512 GB' -> '512gb',
    '55 in' -> '55inch')."""
    out = set()
    for num, unit in VARIANT.findall(text or ""):
        unit = unit.lower()
        if unit in ("in", "inch"):
            unit = "inch"
        out.add(f"{num}{unit}")
    # power-bank titles write 20000mAh as "20k"; the guard keeps "4K"
    # (a resolution, not a capacity) from becoming a bogus 4000mah token
    for num in K_MAH.findall(text or ""):
        mah = int(float(num) * 1000)
        if mah >= 10000:
            out.add(f"{mah}mah")
    return out


def split_variant(token: str) -> tuple[str, str]:
    """'512gb' -> ('512', 'gb')."""
    found = re.match(r"([\d.]+)([a-z]+)$", token)
    return (found.group(1), found.group(2)) if found else (token, "")


def required_variants(spec: dict) -> set[str]:
    """The variant the question itself demands, from its query words."""
    return variants_of(spec["query"])


def engine_pick(reply: dict) -> dict | None:
    """The first priced answer in a product_search reply, either shape."""
    picks = reply.get("picks") or []
    if picks:
        return picks[0]
    if reply.get("pick"):
        return reply["pick"]
    if reply.get("trusted_pick"):
        return reply["trusted_pick"]
    offers = reply.get("offers_passed_gate") or []
    return offers[0] if offers else None


# ------------------------------------------------------------ page parsing --

def _text_of(html_fragment: str) -> str:
    import html as html_mod
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html_fragment,
                  flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(html_mod.unescape(text).split())


def parse_bing_offers(page_html: str) -> list[dict]:
    """Every priced buying option on a Bing Shopping product page.

    Each block carries its own price (data-price-display) and its own
    merchant link (title + outbound href); the block's text carries the
    offer's title/condition wording."""
    offers = []
    for match in re.finditer(r'data-price-display="([^"]+)"', page_html):
        window = page_html[match.start():match.start() + 4000]
        link = re.search(r'title="([^"]{2,60})"[^>]*href="(https?://[^"]+)"',
                         window)
        if not link:
            link = re.search(r'href="(https?://[^"]+)"[^>]*title="([^"]{2,60})"',
                             window)
            seller = link.group(2) if link else ""
            href = link.group(1) if link else ""
        else:
            seller, href = link.group(1), link.group(2)
        if not seller:
            continue
        offers.append({
            "seller": seller,
            "price": price_of(match.group(1)),
            "text": _text_of(window)[:400],
            "href": href,
        })
    return offers


def parse_jsonld_offers(page_html: str) -> list[dict]:
    """schema.org Product offers (price + condition) on a seller page."""
    offers = []
    for blob in re.findall(r'<script type="application/ld\+json">(.*?)</script>',
                           page_html, re.S):
        try:
            data = json.loads(blob)
        except ValueError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if not isinstance(item, dict) or item.get("@type") != "Product":
                continue
            raw = item.get("offers") or {}
            for offer in raw if isinstance(raw, list) else [raw]:
                if not isinstance(offer, dict):
                    continue
                condition = str(offer.get("itemCondition", ""))
                offers.append({
                    "seller": str((offer.get("seller") or {}).get("name", ""))
                    if isinstance(offer.get("seller"), dict) else "",
                    "price": price_of(offer.get("price")),
                    "text": f"{item.get('name', '')} {condition}",
                    "href": "",
                })
    return offers


def page_title(page_html: str) -> str:
    found = re.search(r"<title>(.*?)</title>", page_html, re.S)
    return _text_of(found.group(1)) if found else ""


# -------------------------------------------------------------- verification --

def catalog_id(url: str | None) -> str | None:
    """The Google Shopping catalog id inside a pick's listing URL."""
    found = re.search(r"catalogid:(\d+)", url or "")
    return found.group(1) if found else None


def variant_states(wanted: set[str], seen_vars: set[str]) -> list[str]:
    """Per wanted variant: confirmed / conflict / unstated in a text."""
    states = []
    for token in wanted:
        num, unit = split_variant(token)
        same_unit = {v for v in seen_vars if split_variant(v)[1] == unit}
        if token in same_unit:
            states.append("confirmed")
        elif same_unit:
            states.append("conflict")
        else:
            states.append("unstated")
    return states


def verify_feed(pick: dict, spec: dict, feed: dict | None) -> dict:
    """Keyed path: check the pick against its own offer record in the
    Serper Shopping response behind its Google Shopping URL.

    Google serves this environment a degraded search page with no offer
    data, and the repo's own reader refuses this sandbox's addresses, so
    the listing page itself cannot be read here. The feed record is the
    listing the price came from -- not a different page found by
    re-searching, which was the old checker's flaw. It proves the engine
    reported its listing faithfully; it does not independently prove the
    seller's live page shows the same price today."""
    out: dict[str, Any] = {
        "claimed_price": price_of(pick.get("price")),
        "listing_price": None, "listing_url": pick.get("url"),
        "pick_variant": "", "page_variant": "",
        "pick_condition": condition_of(pick.get("title", "")),
        "page_condition": "", "verdict": None,
        "verified_via": "listing feed (Serper response)",
    }
    if not feed:
        out["verdict"] = ("unverifiable: the shopping response behind the "
                          "pick was not captured")
        return out
    cid = catalog_id(pick.get("url"))
    items = feed.get("shopping") or []
    record = next((i for i in items if catalog_id(i.get("link")) == cid),
                  None) if cid else None
    if record is None:
        same = [i for i in items
                if seller_key(str(i.get("source", "")))
                == seller_key(pick.get("seller", ""))
                and price_of(i.get("price")) == out["claimed_price"]]
        if len(same) > 1:
            out["verdict"] = ("unverifiable: several feed offers share the "
                              "pick's seller and price; no catalog id to "
                              "tell them apart")
            return out
        record = same[0] if same else None
    if record is None:
        out["verdict"] = ("differs: the pick is absent from its own listing "
                          "feed (no offer with its catalog id, seller and price)")
        return out
    out["listing_price"] = price_of(record.get("price"))
    feed_title = str(record.get("title", ""))
    out["page_condition"] = condition_of(feed_title)
    wanted = required_variants(spec)
    feed_vars = variants_of(feed_title)
    pick_vars = variants_of(pick.get("title", ""))
    out["pick_variant"] = ", ".join(sorted(pick_vars & wanted)) or "-"
    out["page_variant"] = ", ".join(sorted(feed_vars & wanted)) or "-"
    if wanted:
        states = variant_states(wanted, feed_vars)
        if "conflict" in states:
            out["verdict"] = "variant-mismatch"
            return out
        if "unstated" in states:
            out["verdict"] = ("unverifiable: the listing title does not state "
                              "the variant the question asked for")
            return out
    if out["page_condition"] != "new":
        out["verdict"] = ("condition-mismatch: the priced listing is "
                          f"{out['page_condition']}, presented as a plain price")
        return out
    if out["claimed_price"] is not None and \
            abs(out["listing_price"] - out["claimed_price"]) < 0.011:
        out["verdict"] = "match"
    else:
        out["verdict"] = "differs"
    return out


def fetch(url: str) -> tuple[str, str, int]:
    """(final URL, HTML, status) for the pick's own listing URL."""
    import httpx
    reply = httpx.get(url, follow_redirects=True, timeout=25, headers=UA)
    return str(reply.url), reply.text, reply.status_code


def verify(pick: dict, spec: dict, feed: dict | None = None) -> dict:
    """Check the pick's price on the very listing the pick came from."""
    url = pick.get("url")
    if feed is not None and (not url
                             or "google.com" in (urlparse(url).hostname or "")):
        return verify_feed(pick, spec, feed)
    out: dict[str, Any] = {
        "claimed_price": price_of(pick.get("price")),
        "listing_price": None, "listing_url": pick.get("url"),
        "pick_variant": "", "page_variant": "",
        "pick_condition": condition_of(pick.get("title", "")),
        "page_condition": "", "verdict": None,
        "verified_via": "listing page",
    }
    if not url:
        out["verdict"] = "unverifiable: pick carried no listing URL"
        return out
    try:
        final_url, page_html, status = fetch(url)
    except Exception as exc:  # fetch failure is a reason, not a crash
        out["verdict"] = f"unverifiable: listing fetch failed ({type(exc).__name__})"
        return out
    out["listing_url"] = final_url
    if status != 200:
        out["verdict"] = f"unverifiable: listing page answered HTTP {status}"
        return out
    host = urlparse(final_url).hostname or ""
    offers = (parse_bing_offers(page_html) if "bing.com" in host
              else parse_jsonld_offers(page_html))
    if not offers:
        out["verdict"] = "unverifiable: no priced offers extractable from the listing page"
        return out
    mine = [o for o in offers
            if seller_key(o["seller"]) == seller_key(pick.get("seller", ""))]
    if not mine:
        out["verdict"] = ("unverifiable: the pick's seller is not among the "
                          "offers on its own listing page")
        return out
    prices = {o["price"] for o in mine if o["price"] is not None}
    if len(prices) != 1:
        out["verdict"] = ("unverifiable: the pick's seller shows several "
                          "different prices on the listing page")
        return out
    offer = mine[0]
    out["listing_price"] = offer["price"]
    out["page_condition"] = condition_of(offer["text"])

    wanted = required_variants(spec)
    title = page_title(page_html)
    pick_vars = variants_of(pick.get("title", ""))
    page_vars = variants_of(f"{title} {offer['text']}")
    out["pick_variant"] = ", ".join(sorted(pick_vars & wanted)) or "-"
    out["page_variant"] = ", ".join(sorted(page_vars & wanted)) or "-"
    if wanted:
        states = variant_states(wanted, page_vars)
        if "conflict" in states:
            out["verdict"] = "variant-mismatch"
            return out
        if "unstated" in states:
            out["verdict"] = ("unverifiable: the listing page does not state "
                              "the variant the question asked for")
            return out
    if out["pick_condition"] != out["page_condition"]:
        out["verdict"] = "condition-mismatch"
        return out
    if out["claimed_price"] is not None and \
            abs(offer["price"] - out["claimed_price"]) < 0.011:
        out["verdict"] = "match"
    else:
        out["verdict"] = "differs"
    return out


# --------------------------------------------------------------------- run --

def run_question(spec: dict) -> dict:
    """Ask product_search once, then verify its pick on its own listing."""
    from thrifty_search import server

    reply = json.loads(server.product_search(spec["query"]))
    pick = engine_pick(reply)
    row: dict[str, Any] = {
        "id": spec["id"], "kind": spec["kind"], "query": spec["query"],
        "source": reply.get("source"), "pick": pick,
        "refusal": reply.get("refusal"),
        "fallback": reply.get("fallback"), "verdict": None,
    }
    if pick:
        feed = None
        if os.environ.get("SERPER_API_KEY"):
            # the response the engine just used, served from the memo
            # cache: this re-read spends no credits
            from thrifty_search import price_check
            try:
                # the second search, if it made one, is where the pick
                # may have come from
                first = price_check.search_text(spec["query"])
                replies = [price_check.fetch_shopping(text)[0] for text in
                           reply["meta"].get("searches", [first])]
                feed = {"shopping": [item for one in replies
                                     for item in one["shopping"]]}
            except Exception:
                feed = None
        row.update(verify(pick, spec, feed))
    return row


def report(rows: list[dict], mode: str) -> str:
    """The corrected headline, then the per-question table."""
    priced = [r for r in rows if r["pick"]]
    verdicts = Counter((r["verdict"] or "").split(":")[0] for r in priced)
    verified = verdicts["match"] + verdicts["differs"] \
        + verdicts["condition-mismatch"] + verdicts["variant-mismatch"]
    via = Counter(r.get("verified_via", "?") for r in priced
                  if (r["verdict"] or "").split(":")[0] in
                  ("match", "differs", "condition-mismatch", "variant-mismatch"))
    via_text = ", ".join(f"{n} via {name}" for name, n in via.items())
    lines = [
        f"Mode: {mode}. {len(rows)} questions, {len(priced)} returned a price.",
        f"Of {len(priced)} prices: {verified} verified ({via_text}), "
        f"{verdicts['match']} matched, {verdicts['differs']} differed, "
        f"{verdicts['condition-mismatch']} condition-mismatch, "
        f"{verdicts['variant-mismatch']} variant-mismatch, "
        f"{verdicts['unverifiable']} unverifiable (reasons in the table).",
        "",
        "| Id | Query | Claimed | Listing | Pick variant/cond | Page variant/cond | Verdict |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        if not r["pick"]:
            why = "refused, no price"
            if r["refusal"]:
                why = str(r["refusal"])[:70]
            lines.append(f"| {r['id']} | {r['query']} | - | - | - | - | {why} |")
            continue
        pick = r["pick"]

        def fmt(v: Any) -> str:
            return f"${v:,.2f}" if isinstance(v, (int, float)) else "-"
        lines.append(
            f"| {r['id']} | {r['query']} | {fmt(r['claimed_price'])} "
            f"({pick.get('seller', '')}) | {fmt(r['listing_price'])} | "
            f"{r['pick_variant']}/{r['pick_condition']} | "
            f"{r['page_variant']}/{r['page_condition']} | {r['verdict']} |")
    return "\n".join(lines)


CREDIT_CAP = 200  # Rohit's budget for this run; he holds ~308 in total


def _name(query: str) -> str:
    import hashlib
    return hashlib.sha256(query.encode()).hexdigest()[:24]


def _counted(fetch: Any, memo: Any) -> Any:
    """Count Shopping requests (2 credits), which do not go through
    serper.post, and keep each reply so it is paid for once."""
    def fetch_counted(query: str) -> tuple[dict, bool]:
        path = memo.directory / f"shopping-{_name(query)}.json"
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8")), False
        with memo.lock:
            if memo.spent() + 2 > CREDIT_CAP:
                raise RuntimeError("Serper credit cap reached")
            with memo.ledger.open("a") as fh:
                fh.write("2\n")
        data, cached = fetch(query)
        path.write_text(json.dumps(data), encoding="utf-8")
        return data, cached
    return fetch_counted


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--work", type=Path, required=True,
                        help="directory outside the repository")
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--vault-key", action="store_true",
                        help="take SERPER_API_KEY from the custom.serper "
                        "vault connection (surrogate, in-process only)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.ERROR)
    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))[:args.limit]
    args.work.mkdir(parents=True, exist_ok=True)
    saved = args.work / "rows2.json"
    done = json.loads(saved.read_text(encoding="utf-8")) if saved.exists() else {}

    if args.vault_key:
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import dynamic_credential_entry
        entry = dynamic_credential_entry("custom.serper")
        os.environ["SERPER_API_KEY"] = str(entry["surrogate"]).strip()

    keyed = bool(os.environ.get("SERPER_API_KEY"))
    mode = "KEYED (Google Shopping via Serper, vault key)" if keyed else \
        "KEYLESS (Bing Shopping fallback; 0 Serper credits)"
    spent = 0
    with tempfile.TemporaryDirectory(prefix="ts-valid2-") as state:
        common.isolate(state, keyless=not keyed)
        memo = None
        if keyed:
            import run_accuracy_eval as accuracy
            from thrifty_search import price_check, serper
            accuracy.CREDIT_CAP = CREDIT_CAP
            memo = accuracy.SerperMemo(args.work / "serper", serper.post)
            serper.post = memo
            price_check.fetch_shopping = _counted(
                price_check.fetch_shopping, memo)
        for spec in questions:
            if str(spec["id"]) in done:
                continue
            if memo is not None and memo.spent() + 4 > CREDIT_CAP:
                print(f"Stopping at the credit cap ({CREDIT_CAP}).")
                break
            done[str(spec["id"])] = run_question(spec)
            saved.write_text(json.dumps(done, indent=1), encoding="utf-8")
            print(spec["id"], done[str(spec["id"])]["verdict"],
                  f"(credits so far: {memo.spent() if memo else 0})",
                  flush=True)
        if memo is not None:
            spent = memo.spent()
    rows = [done[str(s["id"])] for s in questions if str(s["id"]) in done]
    print("\n" + report(rows, mode))
    print(f"Serper credits used by this run: {spent} (cap {CREDIT_CAP})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
