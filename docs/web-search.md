# Web search

## Routes

| Question | Source | Without `SERPER_API_KEY` |
|---|---|---|
| Common US yearly tax limits | table shipped with the package, citing irs.gov | same |
| Weather | Open-Meteo | same |
| News | Google News through Serper, else RSS | RSS (BBC, NPR, Guardian) |
| Time, exchange rate, software release | Open-Meteo, Frankfurter, endoflife.date | same |
| Package version | PyPI, npm registry and their download statistics | same |
| Research papers | arXiv | same |
| Crypto price | CoinGecko | same |
| Places, videos, job listings | Serper | web search |
| Stock, ETF and index quotes | Yahoo Finance, then the Serper answer box | Yahoo Finance |
| Scores and standings | ESPN, then the Serper answer box | ESPN |
| Programming how-tos | web search plus Stack Exchange | same |
| Everything else | Bing, Wikipedia and any keyed sources | Bing and Wikipedia |

Routing is rule-based. Each route can be turned off under `[routes]`. A company
name becomes a ticker only on a clear match.

Some yearly figures (401k/403b, IRA, HSA, health FSA, standard deduction, gift
exclusion) are answered from
[`yearly_limits.json`](../src/thrifty_search/yearly_limits.json), which covers
tax years 2025 and 2026, records its source and check date, and makes no
request. A question with no year means the current year. A question the table
does not cover goes to web search, where a figure is named only when sources tie
it to the asked quantity, coverage and year; otherwise the reply says none is
confirmed.

The Yahoo Finance and ESPN endpoints are **unofficial** and may change, refuse
requests or be restricted by those sites' terms. Turn them off with
`[routes] yahoo = false` and `espn = false`.

## When search fails

If the normal search fails, runs out of time, finds nothing or finds only
off-topic records, the server answers from an old cache entry (marked `STALE`,
not for time-sensitive questions) or from backup sources, and says so in
`notice`. With `[fallback] scrape = true` (default) it also reads up to four
candidate pages and returns matching passages. That page reader sends its own
user agent, obeys `robots.txt`, and skips pages that refuse it.

Page fetching is limited to http and https on public addresses, checked after
every redirect, and to 2 MB per page. Behind an HTTP proxy the proxy makes the
connection, so only the name lookup is checked.

## Example

`web_search("latest python version")`

```json
{"question":"latest python version","records":[{"title":"Latest Python version","url":"https://endoflife.date/python","snippet":"Latest Python: 3.15.3 (released 2026-12-08).","key_facts":"Other recent release lines: 3.14.11, 3.13.18, 3.12.16. Source: endoflife.date (community maintained)."}],"meta":{"cache_hit":false,"approx_tokens":61,"n_records":1,"tier":"core","savings":{"approx_tokens":61,"browsing_equiv_tokens":8591,"saved_tokens":8530}},"savings_line":"Tokens saved (estimate): 8,530"}
```

Token counts are estimates (characters / 4). `meta.savings` is the
per-call estimate against the fixed browsing baseline the
[usage report](usage-report.md) totals by day. `savings_line` is the same
figure as a ready-made line that Claude is told to end its answer with, adding
the numbers when it made several searches. A failed search, a refusal or a
reply with a notice carries neither. Without a search key, a
reply with the default budget may use up to about 1,500 tokens, because
nothing else checks the answer.
