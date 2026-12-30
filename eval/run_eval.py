"""Price-check eval over the queries in products.json.

Live (2 Serper credits per uncached query):
    python eval/run_eval.py --label first
Re-score saved responses without any API call:
    python eval/run_eval.py --label second --replay first
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

from thrifty_search import config, price_check

EVAL_DIR = Path(__file__).resolve().parent
PACE_SECONDS = 1.0


def _label(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", value):
        raise argparse.ArgumentTypeError("use letters, digits, dot, dash, underscore")
    return value


def _fetch_live(product: str, raw_path: Path) -> dict[str, Any]:
    record: dict[str, Any] = {"query": product}
    query = price_check.parse_request(" ".join(product.split())).product
    try:
        response, cached = price_check.fetch_shopping(query)
    except price_check.SerperError as exc:
        # a rejected key would fail every remaining query the same way
        if str(exc).endswith(("HTTP 401", "HTTP 403")):
            raise SystemExit(f"aborting: {exc}") from None
        record["error"] = str(exc)
    else:
        record.update(response=response, cached=cached)
    raw_path.write_text(json.dumps(record, indent=1), encoding="utf-8")
    return record


def _load_saved(product: str, raw_path: Path) -> dict[str, Any]:
    try:
        record: dict[str, Any] = json.loads(raw_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"query": product, "error": "no saved response"}
    if record.get("query") != product:
        raise SystemExit(f"{raw_path.name} was recorded for a different query")
    return record


def _score(record: dict[str, Any]) -> dict[str, Any]:
    if "error" in record:
        result = price_check.evaluate(record["query"], {"shopping": []})
        result["refusal"] = f"ERROR: {record['error']}"
    else:
        result = price_check.evaluate(
            record["query"], record["response"], cached=record.get("cached", False)
        )
    verdict = "priced" if result["trusted_pick"] else "refused"
    return {"verdict": verdict, **result}


def _describe(offer: dict[str, Any] | None) -> str:
    if offer is None:
        return "-"
    title = offer["title"].replace("|", "/")[:80]
    seller = offer["seller"].replace("|", "/")
    why = offer.get("rejected_because")
    return f"${offer['price']:,.2f} {seller}: {title}" + (f" [{why}]" if why else "")


def _markdown(label: str, results: list[dict[str, Any]]) -> str:
    verdicts = Counter(r["verdict"] for r in results)
    lines = [
        f"# Price eval {label}",
        "",
        f"{verdicts['priced']} priced, {verdicts['refused']} refused, "
        f"{len(results)} total. A priced row is not a correct row: check each.",
        "",
        "| # | product | verdict | best | cheapest_raw | rejected / refusal |",
        "|---|---|---|---|---|---|",
    ]
    for number, result in enumerate(results, 1):
        reasons = ", ".join(f"{k}={v}" for k, v in result["rejection_reasons"].items())
        if result["refusal"]:
            reasons = f"{result['refusal']} {reasons}".strip()
        cells = (
            str(number),
            result["query"].replace("|", "/"),
            result["verdict"],
            _describe(result["trusted_pick"]),
            _describe(result["raw_cheapest_gate_off"]),
            reasons,
        )
        lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    """Parse arguments, run or replay, and write the two result files."""
    parser = argparse.ArgumentParser(description="Run the price-check eval.")
    parser.add_argument("--label", required=True, type=_label)
    parser.add_argument(
        "--replay", type=_label, metavar="LABEL", help="re-score eval/raw-LABEL offline"
    )
    args = parser.parse_args()

    json_path = EVAL_DIR / f"results-{args.label}.json"
    md_path = EVAL_DIR / f"results-{args.label}.md"
    raw_dir = EVAL_DIR / f"raw-{args.replay or args.label}"
    taken = [json_path, md_path] + ([] if args.replay else [raw_dir])
    if existing := [p.name for p in taken if p.exists()]:
        raise SystemExit(f"refusing to overwrite: {', '.join(existing)}")
    if args.replay and not raw_dir.is_dir():
        raise SystemExit(f"nothing to replay: {raw_dir.name} does not exist")
    if not args.replay and not config.serper_usable():
        raise SystemExit("set SERPER_API_KEY (and keep [sources.serper] enabled)")

    products: list[str] = json.loads(
        (EVAL_DIR / "products.json").read_text(encoding="utf-8")
    )
    if not args.replay:
        raw_dir.mkdir()
    results = []
    for number, product in enumerate(products, 1):
        raw_path = raw_dir / f"{number:03}.json"
        if args.replay:
            record = _load_saved(product, raw_path)
        else:
            record = _fetch_live(product, raw_path)
        results.append(_score(record))
        print(f"{number}/{len(products)} {results[-1]['verdict']}")
        if not args.replay and not record.get("cached") and number < len(products):
            time.sleep(PACE_SECONDS)

    with json_path.open("x", encoding="utf-8") as handle:
        json.dump(results, handle, indent=1)
    with md_path.open("x", encoding="utf-8") as handle:
        handle.write(_markdown(args.label, results))
    print(f"wrote {json_path.name} and {md_path.name}")


if __name__ == "__main__":
    main()
