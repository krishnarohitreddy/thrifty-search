# Usage report

```sh
thrifty-search report
```

It opens a local page showing, for each day, your questions, the searches
made for each, their answers and the estimated tokens saved.

## One question, several searches

An assistant often searches more than once for one question, rewriting it
as it goes. The page lists those searches under the question, with their
tokens added up, the **Final answer** (see below) and a **Timeline**: every
call on one time axis, each a collapsed row that opens to show its steps (the query rewrites,
each source searched with the query it was sent, page reads, filters and
extraction), like a distributed trace in an APM tool.

The server never sees your message, only the search text, so the assistant
passes a short label for your question (at most about 12 words, to keep it
cheap) to each tool as `user_question`. Calls with the same label within 30
minutes are one question, also when another question was searched in between.
Calls logged without one (an assistant that leaves it out, or an older version)
are grouped when each began within 90 seconds of the last one ending, for at
most 10 minutes. The top of the page
counts questions and searches separately.

## Final answers

In Claude Code, `./setup.sh` adds a `Stop` hook that runs
`thrifty-search log-reply` after every reply. If the turn used a
thrifty-search tool, it reads your message and the assistant's final answer
(the text after its last tool call) from the session's transcript and adds
them to the request log, with the searches that turn made, so that two sessions
searching at once keep their own answers. The report heads the question with your exact words
and shows the answer, collapsed, above the searches made for it. A message you send
while the assistant is still working counts as a new question.

Other clients have no such hook, so their questions are headed by the
`user_question` label and have no final answer. `THRIFTY_SEARCH_REPLIES=0`
turns the hook off, and so does `THRIFTY_SEARCH_TRACE=counts`;
`thrifty-search uninstall` removes it. Very long answers are shortened.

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

Open **Answer** under a search to see what the caller got and, below it,
**How the search went**: the steps behind it. This comes from the `trace` field of
the request log; calls logged by an older version have none.

The steps are drawn as a waterfall, as in an APM trace view: one bar per step,
placed where it started on the call's time axis and as long as it took, so
searches and page reads that ran side by side overlap. Hover a bar for its
counts. The numbered list under it is the same steps as text.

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
the order they finished. Calls logged before steps had start times show each step's
length as a bar from zero instead, without overlaps.

Traces hold counts, reasons and timings, never page text. They take room in the
request log, so its size limit may be reached sooner.
`THRIFTY_SEARCH_TRACE=counts` leaves queries and addresses out of them, and
keeps your question and the final answer out of the log. The search text itself
is still logged.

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
