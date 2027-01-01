# Benchmarks

## Web search: run it yourself

From a fresh clone (Python 3.11+):

```sh
./benchmark.sh
```

The first run creates `./.venv` and installs the package from PyPI. It then
asks the same questions of `web_search` and of a baseline, and prints found
rate, median tokens and the ids each side missed.

| Option | Effect |
|---|---|
| `--keyless` | ignore every search key; spends nothing |
| `--questions holdout` | 60 questions the engine was not tuned on |
| `--limit N` | only the first N questions |
| `--max-credits N` | Serper cap, default 300 |
| `--out FILE` | save per-question rows (third-party text: do not commit) |

**Questions.** The default, `fair50`, is 50 ids (`FAIR50` in
[`run_accuracy_eval.py`](../eval/run_accuracy_eval.py)) from
[`batch_questions_1_275.json`](../tests/batch_questions_1_275.json), each with
the expected words fixed in advance. The engine was developed against that
pool, so use `holdout`
([`holdout_questions.json`](../eval/holdout_questions.json)) for unseen ones.

**Measures.** *Found* means the expected words appear: in the returned records
for Thrifty Search, anywhere in the text for the baseline, which favours the
baseline. It does not show the answer is right. *Tokens* are characters / 4.

**Baseline.** One search as asked, then the top 3 result pages (up to 20,000
characters each; pages robots.txt disallows are skipped). It is a script, not
an agent's built-in browsing, so its figures differ from the browsing figures
in [why-thrifty-search.md](why-thrifty-search.md).

**Without a key** it runs, but both sides search Bing (and Wikipedia) instead
of Google: expect a lower found rate and run-to-run variation, and no Serper
baseline. With `SERPER_API_KEY` set, the baseline is a Google search and other
keys you have set are used by Thrifty Search too.

**What leaves your machine.** Your search calls and the requests for result
pages and their robots.txt. The script turns off the blocklist downloads, Quad9
lookups and any model calls, ignores your config file, and deletes its cache
and log when it ends.

One run on 2027-01-01, `--keyless`, `fair50`:

| | Found | Found rate | Median tokens |
|---|---|---|---|
| Thrifty Search | 40/50 | 80.0% | 967 |
| Regular search | 20/50 | 40.0% | 5,568 |

The low baseline reflects what free Bing returned to this script that day, not
what an agent with a browser would find. A keyed run of the first 10 questions
the same day: 10/10 both, 588 against 6,128 median tokens (30 credits). The full
keyed run has not been made with this script.
