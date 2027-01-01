# Free sources for no-key mode: findings

Question ([discussion 11](https://github.com/krishnarohitreddy/thrifty-search/discussions/11)):
can a source that needs no sign-up, or a filter on Bing's results, make no-key
mode find more answers? Checked on 2027-01-01. **Nothing was shipped.**

## Sources

| Candidate | What was seen | Verdict |
|---|---|---|
| DuckDuckGo instant-answer API | Empty for three full questions. "Mount Kilimanjaro" returned the Wikipedia abstract; "kilimanjaro height" returned none. | Adds little: Wikipedia is already searched |
| Marginalia, shared `public` key | HTTP 429, "QPM Limit Exceeded", on the one request made | Not dependable on the shared key |
| Your own SearXNG URL | Not tested: no instance was set up | Open. It passes queries on to other engines, whose terms the user would have to meet |
| Tavily and Exa free tiers | Not tested | Need sign-up; already supported with a key |

Licence and usage terms of these services were not reviewed, and other public
APIs were not surveyed. DuckDuckGo's bot challenge on its HTML page was left
alone.

## Dropping off-topic Bing results

Today web results that share under half of the question's words are dropped
only when Wikipedia returned at least two results. The trial dropped them
whether or not it had, keeping the originals if none would remain
(`keyless.on_topic`).

| 60 holdout questions, no key | Today | Trial |
|---|---|---|
| Answer found | 48 (80.0%) | 49 (81.7%) |
| Median tokens | 740.5 | 746 |
| Mean tokens | 798 | 826 |

This is not a measurable gain. Only three replies differed in size, and all
three grew, which dropping results does not explain; the one extra answer was a
question where the first run got no records at all. The likely cause is that
Wikipedia or Bing refused requests in the first run (53 HTTP 429s from
Wikipedia) and not in the replay. No notice about irrelevant results was
tried on its own: it would not change the found rate.

## Rerun

    python eval/run_accuracy_eval.py engine --keyless --retry-throttled \
        --questions holdout --out /tmp/old --serper-memo /tmp/serper \
        --free-memo /tmp/memo

Then apply the change above and run again with another `--out` and the same
`--free-memo`, so both read the same saved results. Failed and empty replies
are not saved, so a throttled run can still differ.

The holdout set was used only for this comparison, not to choose thresholds.
A next attempt should tune on `tests/batch_questions_1_275.json` first.
