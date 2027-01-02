# Usage report

```sh
thrifty-search report
```

It opens a local page showing, for each day, your queries, their answers
and the estimated tokens saved.

The page is written to `~/.cache/thrifty-search/report.html` (replaced
each time), loads nothing from the network and is readable only by your
account. It contains your queries and answers, so think before sharing
it. The estimate is the text of the first three pages the call opened (up to
20,000 characters each), minus the tokens it returned. It is still an
estimate: your assistant might have opened other pages, or fewer. Each
`web_search` and full `product_search` reply carries it in `meta.savings`,
with a `savings_line` that Claude repeats at the end of its answer, such as
`Thrifty Search tokens (estimate): 545 used, 6,012 saved`. Used counts the search results
given to Claude, not the rest of the conversation.

Some calls carry neither and show a dash in the report: those that opened no
page (direct answers such as package versions, and Serper shopping prices),
and failed, refused and noticed replies. Calls logged by an older version,
which used a fixed figure, also show a dash and are left out of the totals.

Links on the page let you report a problem, with or without a search's question
and answer, as a public GitHub issue. Nothing is sent until you click one. See
[feedback.md](feedback.md).

## How a search went

Open **Answer** next to a query to see what the caller got and, below it, the
steps behind it. This comes from the `trace` field of the request log; calls
logged by an older version have none.

| Step | Shows |
|---|---|
| `plan` | the searches the question was turned into |
| `search` | one source, the query put to it and how many results it gave |
| `fetch` | one page, and why it could not be read |
| `filter` | results removed or shortened, and why; absent when nothing was |
| `extract` | how many records had key facts |
| `verify` | how many listings passed the product checks, and why others did not |

Where an answer was lost shows up as:

- **Source not reached**: a `search` or `fetch` step with a problem, such as
  `HTTP 429`, `paused` (the source is being rested) or `too_slow`.
- **In the results but not kept**: a `filter` or `verify` step with drops such as
  `off_topic`, `ranked_low`, `weak_match` or `failed_trust_gate`.
- **Cut by budget**: a `filter` step named `token budget` or `reply size`.

A call that ended without an answer names the step that decided it, and the top
of the page counts those calls by step. Steps of parallel searches are listed in
the order they finished.

Traces hold counts, reasons and timings, never page text. They take room in the
request log, so its size limit may be reached sooner.
`THRIFTY_SEARCH_TRACE=counts` leaves out queries and addresses.

## Cleanup

**Cleanup is automatic.** The server tidies up on a background thread at
startup and then hourly, and the log is also trimmed as it is written. No
command or cron job is needed. A report page older than the log's day
limit is deleted too.

| Limit | Default | Override |
|---|---|---|
| Days of log history | 30 | `THRIFTY_SEARCH_LOG_MAX_DAYS` |
| Request log size | 5 MB | `THRIFTY_SEARCH_LOG_MAX_MB` |
| Age of cache entries | 7 days | `THRIFTY_SEARCH_CACHE_MAX_DAYS` |
| Cache size | 100 MB | `THRIFTY_SEARCH_CACHE_MAX_MB` |
| One stored answer | 16,000 characters, then shortened | none |
| One stored trace | 8,000 characters, then shortened | none |
| Queries listed on the page | newest 200 | none |

The oldest entries go first. Trimmed log entries are gone, including from
the daily and overall totals.
