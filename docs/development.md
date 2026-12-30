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
`hybrid.py` and `shopping.py`.

## Tests

```sh
.venv/bin/pip install -e '.[dev,pro]'
cd tests && ../.venv/bin/python -m unittest
cd .. && .venv/bin/ruff check .
```

With uv: `uv pip install -e '.[dev,pro]'`.

Run unit tests from `tests/`. They need no keys and no network:
`test_000_no_paid_calls.py` removes keys and redirects state before the other
modules load. New tests must fake every request.

## Live runs and evals

These make real requests, and keys in your environment are used and cost money.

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
