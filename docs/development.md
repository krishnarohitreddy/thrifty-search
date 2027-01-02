# Development

## Layout

```
src/thrifty_search/   the package (server.py is the MCP entry point)
tests/                offline unit tests, question lists, run_live_tests.py
eval/                 eval runners and their question lists
scripts/              test_client.py, a live end-to-end smoke test
docs/                 reference documentation
```

A request to `web_search` goes `server.py` to `fallback.py` (time budget) to
`router.py` (tax-limit table and live routes) to `middleware.py` (web search). `product_search` uses
`price_check.py`, `price_rules.py` and `recommend.py` with Serper, else
`hybrid.py` and `shopping.py`; `handoff.py` words what a refusal passes on.
`read_page` is `readpage.py`, with `pagebrowser.py`, `egress.py` and
`pagecontent.py`. `trace.py` collects how each call went for the request log; a
new source or filter should add its step there.

Releasing and directory listings: [publishing.md](publishing.md). Recording
the demo: [demo.md](demo.md).

## Tests

```sh
.venv/bin/pip install -e '.[dev,pro,browser]'
cd tests && ../.venv/bin/python -m unittest
cd .. && .venv/bin/ruff check .
```

With uv: `uv pip install -e '.[dev,pro,browser]'`.

Run unit tests from `tests/`. They need no keys and no network:
`test_000_no_paid_calls.py` removes keys and redirects state before the other
modules load. New tests must fake every request.

## Live runs and evals

The web-search and product-search benchmarks are described in
[benchmarks.md](benchmarks.md).

These make real requests, and keys in your environment are used and cost money.

`read_page` over a list of sites (no keys used; needs the browser, installed
with `thrifty-search install-browser`):

```sh
.venv/bin/python eval/run_page_eval.py --sites eval/page_sites.txt --shard 1/4 \
    --out eval/results-pages-1.jsonl --concurrency 8
.venv/bin/python eval/run_page_eval.py --summary eval/results-pages-*.jsonl
```

Rerunning the command resumes; `--rerun timeout,error` reads those again. State
goes to a temporary directory. Results are third-party data and are gitignored.

Price check over `eval/products.json` (up to 2 Serper credits per product):

```sh
.venv/bin/python eval/run_eval.py --label first
.venv/bin/python eval/run_eval.py --label rescored --replay first   # no requests
```

It writes `eval/results-<label>.json` and `.md`, keeps raw responses in
`eval/raw-<label>/`, and never overwrites an earlier run. `--replay` needs your
own saved run: raw responses and results are third-party data and are not in the
repository. A "priced" row is not necessarily a correct row.

Search check over `eval/search_questions.json`:

```sh
.venv/bin/python eval/run_search_eval.py --label first
```

A pass means expected strings appear in the returned records, not that the
records are right. Ranking heuristics were developed against this question pool,
so treat the score as a regression check, not accuracy on unseen questions.
