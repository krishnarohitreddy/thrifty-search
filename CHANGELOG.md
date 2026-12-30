# Changelog

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Nothing has been released yet.

## [Unreleased]

### Added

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

### Fixed

- News questions with a month and year, extra words, or worded as "did X
  respond to Y" or "what did X say about Y" now get headlines; when none
  matches a news request, the answer carries a notice.

### Changed

- The minimum `mcp` version is 1.22.
- RSS and arXiv feeds are parsed with `defusedxml`, a new dependency.
