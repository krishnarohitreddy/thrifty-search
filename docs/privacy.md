# Privacy: what leaves your machine and what is kept

The project runs no server of its own and contains no telemetry.

## Sent to third parties

| Recipient | What | When |
|---|---|---|
| Bing, Wikipedia | your query and rewrites of it | web and product search |
| DuckDuckGo, Stack Exchange | your query or its keywords | backup search; Stack Exchange also for how-tos |
| Serper, Brave, Tavily, Exa | your query and rewrites | only with that key set |
| Open-Meteo, Frankfurter, endoflife.date, PyPI, npm, arXiv, CoinGecko, Yahoo Finance, ESPN, news feeds | the place, currency, package, symbol, team or topic needed | the matching route |
| Sites in search results | a page request from your IP address | reading result pages |
| Anthropic | question, result records and fetched page text | Pro tier only |
| OpenAI or your planner endpoint | your question | when a planner key is set, unless `LLM_PLANNER_MODE=rules` |

## Kept on disk

In `~/.cache/thrifty-search` (or `THRIFTY_SEARCH_HOME`):

- `requests.jsonl`: every `web_search` and `product_search` query with the full
  response, in plain text. `THRIFTY_SEARCH_LOG=/dev/null` turns it off.
- `report.html`: written only when you run `thrifty-search report`. It contains
  your queries and their answers.
- Cache files: responses for web and product searches, in plain text. Expired
  entries are not served as fresh, and are deleted later.

Cleanup is automatic: the request log keeps at most 30 days and 5 MB, and cache
entries are deleted after 7 days or when the cache passes 100 MB (see the README
for the settings). A report older than the log's day limit is deleted too.
`thrifty-search uninstall` deletes the log, report and cache.

The log and report stay on your device. The server does not upload them, and
the report is a plain file with no scripts or network access; no server or port
is opened for it. Clicking a result link in it visits that site. Your queries themselves still go to the search services
listed above.

The state directory is created as `0700`, and the log, cache and report files as
`0600`, so other accounts on the machine cannot read them (an administrator
still can). Older, more open files of yours are tightened. A directory you name
with `THRIFTY_SEARCH_CACHE_DIR`, or as the parent of `THRIFTY_SEARCH_LOG`, keeps
its permissions if it already exists. Backup or sync tools may still copy these
files elsewhere.

API keys are read from the environment and are not written by the server.
`./setup.sh --with-key` stores `SERPER_API_KEY` in Claude's config in plain
text.

## stderr

The HTTP client logs request URLs, which can contain your query, and warnings
about failed sources. MCP clients often save a server's stderr. Check your
client's logs before sharing them.
