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
with a `savings_line` that Claude repeats at the end of its answer.

Some calls carry neither and show a dash in the report: those that opened no
page (direct answers such as package versions, and Serper shopping prices),
and failed, refused and noticed replies. Calls logged by an older version,
which used a fixed figure, also show a dash and are left out of the totals.

Links on the page let you report a problem, with or without a search's question
and answer, as a public GitHub issue. Nothing is sent until you click one. See
[feedback.md](feedback.md).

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
| Queries listed on the page | newest 200 | none |

The oldest entries go first. Trimmed log entries are gone, including from
the daily and overall totals.
