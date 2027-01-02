# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Nothing has been released yet.

## [Unreleased]

## [0.2.0] - 2027-01-02

### Added

- The usage report lists the searches made for one question under it, with a
  timeline of the calls. Tools take an optional `user_question` (the user's
  question in a few words), logged with each call; calls without it are
  grouped when they ran close together. The report counts questions and
  searches.
- The report shows the final answer under each question, headed by the user's
  exact words. `./setup.sh` adds a Claude Code `Stop` hook running
  `thrifty-search log-reply`, which logs them from the session transcript
  after each reply that searched, with the searches it was written from, so
  sessions searching at once keep their own answers. `THRIFTY_SEARCH_REPLIES=0`
  or `THRIFTY_SEARCH_TRACE=counts` turns it off.
- Trace steps record when they started (`at`) and the trace its length (`ms`).
  The report draws each call's steps as a waterfall, so parallel searches and
  page reads show as overlapping bars, and a question's timeline nests each
  call's steps (query rewrites, searches, page reads) under it.
- Each request-log line has a `trace`: what every source returned, which pages
  were read, what each filter dropped and why, with tokens and timings, and the
  step that decided a refusal. The usage report shows it under the answer.
  `THRIFTY_SEARCH_TRACE=counts` leaves out queries and addresses.
- `thrifty-search feedback`, and links on the usage report page: review a
  report, then open it as a prefilled public GitHub issue. Keys and file paths
  are removed, and a search's question and answer are included only if you
  choose that. There is no MCP tool for it.
- `product_search` leads with the store you name, and says when that store had no
  usable listing. It says when a listing does not state the size asked for, and
  prefers one that does. With a key, it searches once more in other words before
  refusing (2 credits; `THRIFTY_SEARCH_PRODUCT_RETRY=0` turns it off).
- A `product_search` refusal carries `fallback`: the reason, what was tried and
  a query for the caller's own web search. `docs/product-search.md` says how to
  use it without passing a used or refurbished price off as the plain one.
- `./benchmark.sh`: run the web-search benchmark (found rate and median
  tokens against search-and-read) from a fresh clone, with or without a key.
- A 50-question product-search benchmark and its results, misses included
  (`docs/benchmarks.md`).
- Better answers without a search key: keyword Wikipedia queries, off-topic web
  hits dropped, and longer replies (up to about 1,500 tokens by default).

- Known phishing and malware sites are refused: downloaded lists (URLhaus with
  your own key) and a Quad9 host-name check. New dependency: HTTP/2 support for
  `httpx` (`h2`).
- `read_page` MCP tool: the relevant part of one page, with name, price and
  former price for listings. Pages needing JavaScript are rendered in headless
  Chromium, installed by `./setup.sh` (or `thrifty-search install-browser`).
  Sites that block it are reported as blocked.
- Works with version 2 of the MCP Python SDK as well as 1.22 and later.
- `eval/run_page_eval.py` for running `read_page` over many sites.
- `web_search`, `product_search` and `cache_stats` MCP tools.
- Offline daily usage report (`thrifty-search report`); `product_search` calls
  are now logged, and stored files are readable by their owner only.
- Automatic cleanup of the request log, report and cache.
- `./setup.sh`: one-command install and update for Claude Code, undone by
  `thrifty-search uninstall`, which also deletes the local search history.
- Free search over Bing and Wikipedia, with optional Serper, Brave, Tavily and
  Exa sources.
- Dedicated routes for weather, news, time, currency, versions, packages,
  papers, crypto, places, videos, jobs, quotes and scores.
- Table of common US yearly tax limits for 2025 and 2026.
- Time budget with stale-cache, backup-search and page-reading fallbacks.
- Product price checks and rating-based picks with explicit refusals.
- Optional Pro tier and LLM query planner.
- Documentation, contribution guidelines, CI and `py.typed`.
- Claude ends its answer with one line, copied from `savings_line` in search
  replies, such as `Thrifty Search tokens (estimate): 545 used, 6,012 saved`.
  Failed, refused and noticed replies claim no saving. Run `./setup.sh` again to update the `CLAUDE.md` note.
- `meta.savings` on `web_search` and full `product_search` replies: the
  text of the first three pages the call opened, minus what it returned. A
  reply that opened no page carries no estimate. The usage report uses the same
  figure; calls logged with the earlier fixed baseline show a dash.
- MCP directory manifests (`server.json`, `glama.json`). `server.json` names
  no package until there is one on PyPI.
- `thrifty-search --version`.
- A release workflow for PyPI Trusted Publishing, run only by publishing a
  GitHub release; steps in `docs/publishing.md`.
- `scripts/record_demo.sh` and `docs/demo.md`, to record the README demo.

### Fixed

- `./setup.sh` with pipx passes a Python 3.11 or newer interpreter, so it works
  when pipx itself runs on an older one.
- The documented `claude mcp add` uses `--scope user`, and the documented
  manual update keeps the browser extra.
- `thrifty-search uninstall` says that a manually installed package stays.
- README links are absolute, so they also work on PyPI.
- News questions with a month and year, extra words, or worded as "did X
  respond to Y" or "what did X say about Y" now get headlines; when none
  matches a news request, the answer carries a notice.

### Changed

- The README is a short overview; advanced installation, the usage
  report and the limitations moved to `docs/installation.md`,
  `docs/usage-report.md` and `docs/limitations.md`.
- The minimum `mcp` version is 1.22.
- RSS and arXiv feeds are parsed with `defusedxml`, a new dependency.
