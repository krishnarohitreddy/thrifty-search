# Privacy: what leaves your machine and what is kept

The project runs no server of its own and contains no telemetry. Dangerous-site
checks are described in [safety.md](safety.md).

## Sent to third parties

| Recipient | What | When |
|---|---|---|
| Bing, Wikipedia | your query and rewrites of it | web and product search |
| DuckDuckGo, Stack Exchange | your query or its keywords | backup search; Stack Exchange also for how-tos |
| Serper, Brave, Tavily, Exa | your query and rewrites | only with that key set |
| Open-Meteo, Frankfurter, endoflife.date, PyPI, npm, arXiv, CoinGecko, Yahoo Finance, ESPN, news feeds | the place, currency, package, symbol, team or topic needed | the matching route |
| Quad9 | the host name (never the path or query) of each page read and each request its browser makes | page reading; `[safety] quad9 = false` stops it |
| phish.co.za and, with a key, abuse.ch | a list download; no address you visit | daily; `[safety] blocklists = false` stops it |
| Sites in search results | a page request from your IP address | reading result pages |
| The page given to `read_page`, and whatever its scripts load | ordinary browser requests from your IP address | `read_page` |
| GitHub | the report you reviewed, as a public issue | only when you type `send` in `thrifty-search feedback`, or click a feedback link on the report page ([details](feedback.md)) |
| Anthropic | question, result records and fetched page text | Pro tier only |
| OpenAI or your planner endpoint | your question | when a planner key is set, unless `LLM_PLANNER_MODE=rules` |

## Kept on disk

In `~/.cache/thrifty-search` (or `THRIFTY_SEARCH_HOME`):

- `requests.jsonl`: every `web_search`, `product_search` and `read_page` call
  (URL and question) with the full response, in plain text. `THRIFTY_SEARCH_LOG=/dev/null` turns it off.
  Each line also has a trace of the call: the rewrites of your query sent to
  each source, the addresses read (without passwords, secret-looking values or
  fragments), counts, reasons and timings, but no page text.
  `THRIFTY_SEARCH_TRACE=counts` leaves the rewrites and addresses out.
  When the assistant passes it, the line also has `user_question`: a short
  label for the question the search was made for.
  In Claude Code with the hook `./setup.sh` adds, the log also keeps your
  message and the assistant's final answer for every reply that searched,
  read from the session transcript. `THRIFTY_SEARCH_REPLIES=0` turns it off.
  `THRIFTY_SEARCH_TRACE=counts` keeps the label, your message and the answer out
  of the log too. None of them is put in a feedback issue.
- `report.html`: written only when you run `thrifty-search report`. It contains
  your queries and their answers.
- Cache files: responses for web and product searches, in plain text. Expired
  entries are not served as fresh, and are deleted later.

`read_page` addresses with a password, a secret-looking query value or a
`#fragment` are not cached, and those parts are removed before logging. The question, and the page text
returned, are logged as they are.

`blocklists/` holds the downloaded lists.

Cleanup is automatic: the request log keeps at most 30 days and 5 MB, and cache
entries are deleted after 7 days or when the cache passes 100 MB (see the README
for the settings). A report older than the log's day limit is deleted too.
`thrifty-search uninstall` deletes the log, report and cache.

The log and report stay on your device. The server does not upload them, and
the report is a plain file with no scripts or network access; no server or port
is opened for it. Clicking a result link in it visits that site. Clicking a feedback
link opens GitHub with the text it fills in. Your queries themselves still go to the search services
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
