"""
Live test suite for the thrifty-search `web_search` tool.

125 questions (tests/live_questions_100.json), each with an expected-answer
check defined BEFORE the run (same correctness rule as the POC benches:
every expect_all string and at least one expect_any string must appear,
case-insensitively, in the returned RECORDS text — title + snippet +
key_facts; the question text itself is NOT searched).

Run from the project root, inside the project venv:

    THRIFTY_SEARCH_CACHE_DIR=<fresh-dir> .venv/bin/python tests/run_live_tests.py

A FRESH cache dir is required for a genuinely cold run (the runner refuses
to run against the default cache unless --allow-warm-cache is passed, and
prints the cache dir it is using). Each question is called ONCE cold; then
a fixed subset of 10 question ids is called a second time to verify cache
hits (cache_hit true, near-zero latency).

Pacing: LIVE_TEST_PACE s between questions (default 2.0 since round 6,
plus a batch rest every 100 questions). If 10 consecutive questions
return zero records (possible upstream block), the runner pauses 10 s
once; if 20 consecutive return zero records it stops and keeps partial
results.

Outputs (results/):
    <out-prefix>.json  raw per-question data
    <out-prefix>.md    human-readable report (written by this runner)
    (--out-prefix defaults to live-tests-100; --label titles the report,
    e.g. the planner mode under test.)
Token counts are ESTIMATES (the server's own approx_tokens, chars/4).

Each row of the JSON also stores the FULL response payload the server
returned (`response`: {question, records, meta} — every record, not
just the first record's excerpt), matching what the live request log
stores, so any pass/fail can be audited record by record afterwards.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS_DIR = ROOT / "results"
QUESTIONS_FILE = HERE / "live_questions_100.json"
OUT_JSON = RESULTS_DIR / "live-tests-100.json"
OUT_MD = RESULTS_DIR / "live-tests-100.md"

CACHE_RERUN_IDS = [1, 17, 32, 46, 58, 70, 80, 90, 100, 120]  # fixed subset of 10
# Round 6 (source rotation): gentler pacing — 2.0 s between questions
# plus a 60 s rest every 100 questions. Rounds 3–5 at 0.6 s pacing
# collapsed both upstreams mid-run; a slower clean run beats a fast
# blocked one. Override with LIVE_TEST_PACE / LIVE_TEST_BATCH_* env.
PACE_S = float(os.environ.get("LIVE_TEST_PACE", "2.0"))
BATCH_EVERY = int(os.environ.get("LIVE_TEST_BATCH_EVERY", "100"))
BATCH_REST_S = float(os.environ.get("LIVE_TEST_BATCH_REST", "60"))
CALL_TIMEOUT_S = 90


def correct(records_text: str, spec: dict) -> bool:
    low = records_text.lower()
    if any(s.lower() not in low for s in spec.get("expect_all", [])):
        return False
    exp_any = spec.get("expect_any", [])
    if exp_any and not any(s.lower() in low for s in exp_any):
        return False
    return True


def records_text(records: list) -> str:
    parts = []
    for r in records:
        parts.append(str(r.get("title", "")))
        parts.append(str(r.get("snippet", "")))
        parts.append(str(r.get("key_facts", "")))
    return "\n".join(parts)


def excerpt(records: list, n: int = 280) -> str:
    if not records:
        return "(no records)"
    r = records[0]
    txt = f"{r.get('title','')} — {r.get('snippet','')}"
    return txt[:n].replace("\n", " ")


def build_row(spec: dict, r: dict, passed: bool) -> dict:
    """One per-question result row for the run JSON.

    `response` stores the FULL payload the server returned for the
    question ({question, records, meta} — the same shape the live
    request log stores, src/thrifty_search/request_log.py), so a pass
    can be verified against the record that actually carried the
    answer. (Before Dec 28, 2026 only the first record's excerpt was
    kept, which made e.g. round 5's "capital of Canada" pass
    unverifiable: record #1 was a "Capital punishment in Canada"
    article while "Ottawa" sat in a lower record.)
    excerpt_first_record / top_domains / n_records are kept for
    backward compatibility with older run files and tooling.
    """
    extra = ({"time_varying": True} if spec.get("time_varying") else {})
    return {**extra, "id": spec["id"], "category": spec["category"],
            "question": spec["question"],
            "expect_all": spec.get("expect_all", []),
            "expect_any": spec.get("expect_any", []),
            "pass": bool(passed),
            "tool_ok": r["ok"], "error": r["error"],
            "sub_queries": r.get("sub_queries"),
            "planner_mode": r.get("planner_mode"),
            "planner_ms": r.get("planner_ms"),
            "primary_engine": r.get("primary_engine"),
            "engine_served": r.get("engine_served") or {},
            "source_stats": r.get("source_stats"),
            "wall_ms": r["wall_ms"],
            "server_total_ms": r["server_total_ms"],
            "cache_hit": r["cache_hit"],
            "approx_tokens": r["approx_tokens"],
            "n_records": r["n_records"],
            "top_domains": sorted({rec.get("url", "").split("/")[2]
                                   for rec in r["records"]
                                   if "://" in rec.get("url", "")}),
            "excerpt_first_record": excerpt(r["records"]),
            "response": r.get("response")}


async def call_web_search(session, question: str) -> dict:
    t0 = time.perf_counter()
    try:
        res = await asyncio.wait_for(
            session.call_tool("web_search", {"query": question}),
            timeout=CALL_TIMEOUT_S)
        wall_ms = (time.perf_counter() - t0) * 1000
        text = "".join(c.text for c in res.content if c.type == "text")
        data = json.loads(text)
        recs = data.get("records", [])
        meta = data.get("meta", {})
        return {"ok": True, "wall_ms": round(wall_ms, 1),
                "server_total_ms": (meta.get("timings_ms") or {}).get("total_ms"),
                "cache_hit": bool(meta.get("cache_hit")),
                "approx_tokens": meta.get("approx_tokens"),
                "n_records": len(recs),
                "records": recs,
                "response": data,
                "sub_queries": meta.get("sub_queries"),
                "planner_mode": meta.get("planner_mode"),
                "planner_ms": meta.get("planner_ms"),
                "primary_engine": meta.get("primary_engine"),
                "engine_served": meta.get("engine_served") or {},
                "source_stats": meta.get("source_stats"),
                "error": None}
    except Exception as e:  # tool error / timeout / unparseable payload
        wall_ms = (time.perf_counter() - t0) * 1000
        return {"ok": False, "wall_ms": round(wall_ms, 1),
                "server_total_ms": None, "cache_hit": False,
                "approx_tokens": None, "n_records": 0, "records": [],
                "response": None,
                "sub_queries": None, "planner_mode": None,
                "planner_ms": None, "primary_engine": None,
                "engine_served": {}, "source_stats": None,
                "error": f"{type(e).__name__}: {e}"[:300]}


def cache_rerun_specs(questions: list, custom: bool) -> list:
    """The second-call subset: the fixed ids for the default suite, the
    first two questions of a custom file."""
    if custom:
        return questions[:2]
    by_id = {q["id"]: q for q in questions}
    return [by_id[i] for i in CACHE_RERUN_IDS]


def med(vals: list) -> float | None:
    vals = [v for v in vals if v is not None]
    return round(statistics.median(vals), 1) if vals else None


def build_aggregate(rows: list, n_questions: int, rerun: list,
                    stopped_early: str | None) -> dict:
    """The `aggregate` block of a run file, computed from its rows."""
    cats = {}
    for cat in sorted({r["category"] for r in rows}):
        sub = [r for r in rows if r["category"] == cat]
        cats[cat] = {"n": len(sub), "pass": sum(r["pass"] for r in sub),
                     "median_wall_ms": med([r["wall_ms"] for r in sub]),
                     "median_tokens": med([r["approx_tokens"] for r in sub])}

    fails = [r for r in rows if not r["pass"]]
    causes = Counter()
    for r in fails:
        if not r["tool_ok"]:
            causes["tool_error_or_timeout"] += 1
        elif r["n_records"] == 0:
            causes["empty_result"] += 1
        elif r["category"] == "lead_word_traps":
            causes["lead_word_trap_answer_absent"] += 1
        else:
            causes["answer_absent_from_records"] += 1

    # source-rotation accounting (round 6): per-engine share of
    # sub-query pools, primary-engine split, pass rate by primary,
    # and the server's final cumulative engine stats snapshot.
    engine_share = Counter()
    for r in rows:
        for eng, n in (r.get("engine_served") or {}).items():
            engine_share[eng] += n
    primary_split = Counter(r.get("primary_engine") for r in rows)
    pass_by_primary = {}
    for eng in ("bing", "wiki"):
        sub = [r for r in rows if r.get("primary_engine") == eng]
        if sub:
            pass_by_primary[eng] = {
                "n": len(sub),
                "pass": sum(r["pass"] for r in sub),
                "pass_rate": round(100 * sum(r["pass"] for r in sub)
                                   / len(sub), 1)}
    final_source_stats = next(
        (r["source_stats"] for r in reversed(rows) if r.get("source_stats")),
        None)

    agg = {"n_run": len(rows), "n_questions": n_questions,
           "engine_share_sub_pools": dict(engine_share),
           "primary_split": {str(k): v for k, v in primary_split.items()},
           "pass_by_primary": pass_by_primary,
           "final_source_stats": final_source_stats,
           "pass": sum(r["pass"] for r in rows),
           "pass_rate": round(100 * sum(r["pass"] for r in rows) / len(rows), 1) if rows else None,
           "median_wall_ms": med([r["wall_ms"] for r in rows]),
           "median_server_total_ms": med([r["server_total_ms"] for r in rows]),
           "median_tokens": med([r["approx_tokens"] for r in rows]),
           "cold_cache_hits_unexpected": sum(1 for r in rows if r["cache_hit"]),
           "tool_errors": sum(1 for r in rows if not r["tool_ok"]),
           "empty_results": sum(1 for r in rows if r["n_records"] == 0),
           "stopped_early": stopped_early,
           "by_category": cats,
           "failure_causes": dict(causes),
           "planner_modes": dict(Counter(r.get("planner_mode") for r in rows)),
           "median_planner_ms": med([r.get("planner_ms") for r in rows]),
           "cache_rerun": rerun,
           "cache_rerun_hits": sum(1 for r in rerun if r["cache_hit"])}
    return agg


def render_report(agg: dict, rows: list, header: list[str]) -> str:
    """The Markdown report; `header` is everything above the Totals."""
    lines = list(header)
    lines += ["## Totals", "",
              f"- Questions run: **{agg['n_run']} / {agg['n_questions']}**",
              f"- Passed: **{agg['pass']}** ({agg['pass_rate']}%)",
              f"- Median wall latency (cold): **{agg['median_wall_ms']} ms** "
              f"(server-reported median total: {agg['median_server_total_ms']} ms)",
              f"- Median returned tokens: **{agg['median_tokens']}**",
              f"- Planner: modes served {agg['planner_modes']}, "
              f"median planner time {agg['median_planner_ms']} ms",
              f"- Tool errors/timeouts: {agg['tool_errors']} · "
              f"empty results: {agg['empty_results']} · "
              f"unexpected cold cache hits: {agg['cold_cache_hits_unexpected']}",
              "",
              "## Source rotation (round 6+)", "",
              f"- Sub-query pools served per engine: "
              f"{agg['engine_share_sub_pools']}",
              f"- Questions by primary engine: {agg['primary_split']}",
              f"- Pass rate by primary engine: {agg['pass_by_primary']}",
              f"- Cumulative engine stats at run end: "
              f"{agg['final_source_stats']}",
              "",
              "## By category", "",
              "| Category | Pass | n | Pass % | Median ms | Median tokens |",
              "|---|---|---|---|---|---|"]
    for cat, s in agg["by_category"].items():
        lines.append(f"| {cat} | {s['pass']} | {s['n']} | "
                     f"{round(100*s['pass']/s['n'],1)} | {s['median_wall_ms']} | {s['median_tokens']} |")
    lines += ["", "## Cache re-test (fixed subset, second call)", "",
              f"- Cache hits: **{agg['cache_rerun_hits']} / {len(agg['cache_rerun'])}**", ""]
    for r in agg['cache_rerun']:
        lines.append(f"- #{r['id']} hit={r['cache_hit']} second call "
                     f"{r['wall_ms']} ms (first call {r['first_call_wall_ms']} ms) "
                     f"— {r['question'][:70]}")
    lines += ["", "## Failure analysis", "",
              "Grouped by cause (heuristic, from the recorded data):", ""]
    for cause, n in Counter(agg["failure_causes"]).most_common():
        lines.append(f"- **{cause}**: {n}")
    lines += ["", "Failures in detail:", ""]
    for r in (r for r in rows if not r["pass"]):
        lines.append(f"- #{r['id']} [{r['category']}] {r['question']} — "
                     f"expected all={r['expect_all']} any={r['expect_any']}; "
                     f"subs={r.get('sub_queries')}; "
                     f"records={r['n_records']}; got: {r['excerpt_first_record']}")
    lines += ["", "## Per-question results", "",
              "| # | Category | Result | Wall ms | Tokens | Records | Cache | Question |",
              "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['category']} | "
                     f"{'PASS' if r['pass'] else 'FAIL'} | {r['wall_ms']} | "
                     f"{r['approx_tokens']} | {r['n_records']} | {r['cache_hit']} | "
                     f"{r['question'][:80]} |")
    lines.append("")
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-warm-cache", action="store_true",
                    help="run against the default/existing cache (NOT cold)")
    ap.add_argument("--out-prefix", default="live-tests-100",
                    help="output file prefix in results/ "
                         "(default: live-tests-100)")
    ap.add_argument("--label", default="",
                    help="extra label for the report title (e.g. planner mode)")
    ap.add_argument("--questions", type=Path, default=None,
                    help="question file (default: the 125-question suite); "
                         "with it, an existing results file is never "
                         "overwritten")
    ap.add_argument("--results-dir", type=Path, default=RESULTS_DIR,
                    help="where to write the output files (default: results/)")
    args = ap.parse_args()
    args.results_dir.mkdir(parents=True, exist_ok=True)
    out_json = args.results_dir / f"{args.out_prefix}.json"
    out_md = args.results_dir / f"{args.out_prefix}.md"
    if args.questions and out_json.exists():
        print(f"REFUSING to overwrite {out_json}; pick another "
              "--out-prefix.", flush=True)
        sys.exit(2)

    cache_dir = os.environ.get("THRIFTY_SEARCH_CACHE_DIR")
    if not cache_dir and not args.allow_warm_cache:
        print("REFUSING to run: set THRIFTY_SEARCH_CACHE_DIR to a FRESH "
              "directory so every question is cold, or pass "
              "--allow-warm-cache.", flush=True)
        sys.exit(2)
    print(f"cache dir: {cache_dir or '(default)'}", flush=True)

    questions = json.loads(
        (args.questions or QUESTIONS_FILE).read_text())
    print(f"{len(questions)} questions loaded", flush=True)

    env = {**get_default_environment(), **os.environ}
    params = StdioServerParameters(command=sys.executable,
                                   args=["-m", "thrifty_search"], env=env)

    rows = []
    stopped_early = None
    consecutive_empty = 0
    slowed = False

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            print("TOOLS:", [t.name for t in tools.tools], flush=True)

            for spec in questions:
                r = await call_web_search(session, spec["question"])
                rtext = records_text(r["records"])
                passed = r["ok"] and correct(rtext, spec)
                row = build_row(spec, r, passed)
                rows.append(row)
                print(f"[{spec['id']:>3}/{len(questions)}] "
                      f"{'PASS' if passed else 'FAIL'} "
                      f"{r['wall_ms']:>8.0f} ms tok={r['approx_tokens']} "
                      f"recs={r['n_records']} cache={r['cache_hit']} "
                      f"{spec['question'][:64]}", flush=True)

                if r["n_records"] == 0:
                    consecutive_empty += 1
                else:
                    consecutive_empty = 0
                if consecutive_empty >= 20:
                    stopped_early = (f"Stopped after question {spec['id']}: "
                                     "20 consecutive zero-record results "
                                     "(probable upstream block).")
                    print(stopped_early, flush=True)
                    break
                if consecutive_empty >= 10 and not slowed:
                    slowed = True
                    print("10 consecutive empty results — pausing 10 s "
                          "and continuing at a slower pace.", flush=True)
                    await asyncio.sleep(10)
                if BATCH_EVERY and len(rows) % BATCH_EVERY == 0:
                    print(f"Batch rest: {BATCH_REST_S:.0f} s after "
                          f"{len(rows)} questions.", flush=True)
                    await asyncio.sleep(BATCH_REST_S)
                await asyncio.sleep(PACE_S if not slowed else PACE_S * 1.5)

            # ---- cache re-test: fixed subset of 10, second call ----
            by_id = {r["id"]: r for r in rows}
            rerun = []
            for spec in cache_rerun_specs(questions, bool(args.questions)):
                qid = spec["id"]
                r = await call_web_search(session, spec["question"])
                rerun.append({"id": qid, "question": spec["question"],
                              "cache_hit": r["cache_hit"],
                              "wall_ms": r["wall_ms"],
                              "server_total_ms": r["server_total_ms"],
                              "n_records": r["n_records"],
                              "first_call_wall_ms": by_id[qid]["wall_ms"] if qid in by_id else None,
                              "pass": bool(r["ok"] and correct(records_text(r["records"]), spec))})
                print(f"[cache {qid}] hit={r['cache_hit']} "
                      f"{r['wall_ms']:.1f} ms", flush=True)
                await asyncio.sleep(0.2)

    # ---------------- analysis ----------------
    agg = build_aggregate(rows, len(questions), rerun, stopped_early)
    out_json.write_text(json.dumps({"aggregate": agg, "rows": rows}, indent=2))

    title = ("# Live web_search test suite — "
             + (args.questions.stem if args.questions else "100+ questions"))
    if args.label:
        title += f" — {args.label}"
    header = [title,
              "",
              f"Run: {time.strftime('%Y-%m-%d %H:%M %Z')} via the MCP server "
              f"over stdio (fresh cache dir, every question cold, "
              f"{PACE_S} s pacing, {BATCH_REST_S:.0f} s rest every "
              f"{BATCH_EVERY} questions).",
              "Correctness: POC rule — expect_all + one of expect_any must appear "
              "(case-insensitive) in the returned records' text.",
              "Tokens are the server's estimates (chars/4).",
              ""]
    if stopped_early:
        header += [f"**STOPPED EARLY:** {stopped_early}", ""]
    out_md.write_text(render_report(agg, rows, header))
    print("\nAGGREGATE:", json.dumps(agg, indent=2))
    print(f"Wrote {out_json} and {out_md}")


if __name__ == "__main__":
    asyncio.run(main())
