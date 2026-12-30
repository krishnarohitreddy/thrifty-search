# thrifty-search

A local [MCP](https://modelcontextprotocol.io) server that gives an LLM
token-budgeted web search and a product price search that refuses when it
cannot confirm an offer. It runs on your machine, works without an API key,
and can use your own keys for better coverage.

[![CI](https://github.com/krishnarohitreddy/thrifty-search/actions/workflows/ci.yml/badge.svg)](https://github.com/krishnarohitreddy/thrifty-search/actions)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

Status: alpha, not yet published to PyPI. Developed for macOS and Linux.

## Compared with regular search

| | This server | Regular search |
|---|---|---|
| Median tokens per question | 736 | 9,742 |
| Expected answer found | 80% | 99% |
| What you get back | short ranked records | search results and full page text |

About 13 times fewer tokens, but regular search finds the answer more often.
"Regular search" is an assistant's built-in web search opening the top 3 pages.
Measured on 2026-12-28 with an earlier version of this engine; it was not rerun
and may differ from the assistant you use.

## Why use it

- **Fewer tokens.** Your model gets a few short records, not whole pages.
- **Says when it does not know.** A product search refuses instead of naming an
  unconfirmed price, and a failed search says it failed.
- **No key needed to start.** Free sources work out of the box; your own Serper,
  Brave, Tavily or Exa key adds coverage.
- **Direct answers where possible.** Weather, currency, stock quotes, scores,
  package versions and common US tax limits come from dedicated sources.
- **Local.** The server, cache and logs stay on your machine. Queries still go
  to the search services (see [Privacy](#privacy)).

**Contents:** [Install](#install) ·
[Connect a client](#connect-a-client) ·
[Web search](#web-search) ·
[Product search](#product-search) ·
[Configuration](#configuration) ·
[Sources and costs](#sources-and-costs) ·
[Privacy](#privacy) ·
[Limitations](#limitations) ·
[Documentation](#documentation) ·
[Development](#development) ·
[Licence](#licence)

## Tools

| Tool | What it does |
|---|---|
| [`web_search(query, token_budget=800)`](#web-search) | Small structured records instead of raw pages. |
| [`product_search(query)`](#product-search) | A US price or up to 3 picks, or an explicit refusal. |
| `cache_stats()` | Cache entry counts and TTLs. |

## Usage report

A local page showing, for each day, your queries, their answers and the
estimated tokens saved. After [installing](#install), build it and open it in your browser:

```sh
thrifty-search-report --open
```

The page is written to `~/.cache/thrifty-search/report.html` (replaced each
time), loads nothing from the network and is readable only by your account. It
contains your queries and answers, so think before sharing it. The estimate
compares each call with a fixed assumed baseline, not with a measurement of your
query.

**Cleanup is automatic.** The server tidies up on a background thread at startup
and then hourly, and the log is also trimmed as it is written. No command or
cron job is needed.

| Limit | Default | Override |
|---|---|---|
| Days of log history | 30 | `THRIFTY_SEARCH_LOG_MAX_DAYS` |
| Request log size | 5 MB | `THRIFTY_SEARCH_LOG_MAX_MB` |
| Age of cache entries | 7 days | `THRIFTY_SEARCH_CACHE_MAX_DAYS` |
| Cache size | 100 MB | `THRIFTY_SEARCH_CACHE_MAX_MB` |
| One stored answer | 16,000 characters, then shortened | none |
| Queries listed on the page | newest 200 | none |

The oldest entries go first. Trimmed log entries are gone, including from the
daily and overall totals.

To clear everything sooner, if you want to (`--reset` asks first; `--cache` adds
cached responses, `--yes` skips the question):

```sh
thrifty-search-report --reset
thrifty-search-report --reset --cache --yes
```

## Install

Python 3.11 or newer. From a clone of this repository:

```sh
git clone https://github.com/krishnarohitreddy/thrifty-search.git
cd thrifty-search
```

### One command for Claude Code

```sh
./setup.sh
```

It installs with uv or pipx, registers the server with Claude Code for your user,
and **turns off Claude's built-in web search** so searches go through
thrifty-search (it adds `WebSearch` to `permissions.deny` in
`~/.claude/settings.json` and a short note to `~/.claude/CLAUDE.md`). WebFetch
stays on. It lists every change and asks first, backs up the files it edits, and
asks separately before storing `SERPER_API_KEY`, which Claude keeps in plain
text. `CLAUDE_CONFIG_DIR` is respected. Restart Claude Code afterwards.

```sh
./setup.sh --dry-run     # show the changes only
./setup.sh --uninstall   # undo: removes only what setup added
```

`--yes` skips the confirmation; `--with-key` or `--no-key` answers the key
question.

### Manual install

With [uv](https://docs.astral.sh/uv/):

```sh
uv tool install .
```

Or with [pipx](https://pipx.pypa.io/):

```sh
pipx install .
```

Either one installs two commands on your `PATH`: `thrifty-search`, the server,
and `thrifty-search-report`, the usage report. If your shell cannot find them,
run `uv tool update-shell` or `pipx ensurepath` and open a new terminal. The
server speaks MCP over stdio, so your client starts it for you.

## Connect a client

Desktop apps may not see your shell's `PATH`, so in their config files replace
`/path/to/thrifty-search` with the output of `which thrifty-search`.

**Claude Code**

```sh
claude mcp add thrifty-search -- thrifty-search
```

To pass a key, add `--env SERPER_API_KEY="$SERPER_API_KEY"` before the `--`.

**Claude Desktop** (`claude_desktop_config.json`, opened from Settings,
Developer) and **Cursor** (`~/.cursor/mcp.json`, or `.cursor/mcp.json` in a
project):

```json
{
  "mcpServers": {
    "thrifty-search": {
      "command": "/path/to/thrifty-search",
      "env": {}
    }
  }
}
```

Put keys in `env`, for example `{"SERPER_API_KEY": "..."}`. A client may store
them in plain text, so never commit that file.

To try it without a client (makes live requests, and uses any keys set):

```sh
.venv/bin/python scripts/test_client.py   # needs the development install below
```

## Web search

`web_search` sends each question to the source that fits it, and returns a few
records under a token budget.

| You ask about | Answered from |
|---|---|
| General questions | Bing, Wikipedia and any keyed sources |
| Programming how-tos | web search plus Stack Exchange |
| Weather, time, currency, software and package versions | dedicated free APIs |
| News | Google News with Serper, else RSS |
| Research papers, crypto prices | arXiv, CoinGecko |
| Stock quotes, sports scores | Yahoo Finance, ESPN (unofficial) |
| Places, videos, jobs | Serper, else web search |
| Common US tax limits for 2025 and 2026 | a table that cites irs.gov |

If search fails or finds nothing relevant, it tries backup sources, reads the top
pages, and says so in `notice`. If nothing is readable, it says the search failed.

`web_search("latest python version")`

```json
{"question":"latest python version","records":[{"title":"Latest Python version","url":"https://endoflife.date/python","snippet":"Latest Python: 3.15.3 (released 2026-12-08).","key_facts":"Other recent release lines: 3.14.11, 3.13.18, 3.12.16. Source: endoflife.date (community maintained)."}],"meta":{"cache_hit":false,"approx_tokens":61,"n_records":1,"tier":"core"}}
```

Token counts are estimates (characters / 4). Full routing and fallback rules:
[docs/web-search.md](docs/web-search.md).

## Product search

- **A named product** ("Sony WH-1000XM5"): one price from a seller on a fixed
  trusted list, if a listing title confirms brand, model, size and variant.
- **A kind of product** ("best earbuds under $50"; needs `SERPER_API_KEY`): up
  to 3 models ranked from Google Shopping star ratings, **not from testing**.
- **Otherwise a refusal.** `near_misses` in a refusal
  are not answers.

**Serper shopping sellers are not verified.** The links go to Google Shopping,
not to the store, so the only evidence is the seller name Google reports. Check
price, seller and condition before buying. Full rules:
[docs/product-search.md](docs/product-search.md).

A request too vague to price, from a run with no API keys on 2026-12-30:

`product_search("cheapest one")`, a request too vague to price:

```json
{"mode":"exact","product":"cheapest one","source":"bing","refusal":"REFUSAL: no offer passed the trust gate, so no best price is named.","note":"Sellers checked by link domain where possible. Check before buying."}
```

## Configuration

No configuration is needed. To change sources, routes, fallbacks, cache times or
the token budget, copy `config.example.toml` to `thrifty-search.toml`, or point
`THRIFTY_SEARCH_CONFIG` at a file. API keys are read from environment variables only.

| Variable | Effect |
|---|---|
| `SERPER_API_KEY` | Google results for web search; Google Shopping for product search |
| `BRAVE_API_KEY`, `TAVILY_API_KEY`, `EXA_API_KEY` | Extra web search sources |
| `THRIFTY_SEARCH_CONFIG` | Config file path |
| `THRIFTY_SEARCH_HOME` | Directory for cache and request log (default `~/.cache/thrifty-search`) |
| `THRIFTY_SEARCH_LOG` | Request log path; `/dev/null` keeps none |
| `LLM_PLANNER_MODE` | `rules` stops any LLM query planning |

All variables: [docs/configuration.md](docs/configuration.md).

## Sources and costs

| Source | Key | Cost |
|---|---|---|
| Bing (scraped), DuckDuckGo (scraped, backup), Wikipedia | none | free |
| Open-Meteo, RSS news feeds, Frankfurter, endoflife.date, PyPI, npm, arXiv, CoinGecko, Stack Exchange | none | free, subject to each service's limits |
| Yahoo Finance, ESPN | none | free, **unofficial** endpoints |
| Serper | `SERPER_API_KEY` | 1 credit per web sub-query; 2 per shopping query |
| Brave, Tavily, Exa | own key | billed by each provider |

The Yahoo Finance and ESPN endpoints are **unofficial**: undocumented, with no
service guarantee, and possibly restricted by those sites' terms. Switch them
off with `yahoo = false` or `espn = false` under `[routes]`.

`web_search` usually makes 2-4 sub-queries and calls **every** keyed source for
each, so four keys can mean 16 paid calls for one uncached question. Set only
the keys you want to pay for. Details, including the optional LLM features:
[docs/sources.md](docs/sources.md).

## Privacy

- Your queries are sent to the services that answer them, and the server
  fetches pages from result links.
- `web_search` and `product_search` queries **and responses** are logged in
  plain text in `~/.cache/thrifty-search/requests.jsonl`. The cache there is
  plain text too. Both stay on your device, readable only by your account.
  Both are [cleaned up automatically](#usage-report).
- Request URLs, which can contain your query, are written to stderr, which your
  MCP client may keep in its own logs.
- If `OPENAI_API_KEY` is already in the server's environment, questions are also
  sent to that API for query planning. Set `LLM_PLANNER_MODE=rules` to stop it.

More: [docs/privacy.md](docs/privacy.md).

## Limitations

- Free search scrapes Bing with a browser user agent. It can be blocked,
  throttled or broken by a page change. Check that your use fits each
  service's terms.
- `robots.txt` is checked by the fallback page reader only, not by the normal
  search path's page fetching.
- Without a Serper key, price search often finds little and cannot rank.
- Routing and product matching are rule-based word lists. An unusual brand or
  phrasing can be read the wrong way.
- Product condition and variant are read from listing titles. Shipping, tax,
  stock and membership pricing are ignored.
- Ratings can be pooled across sizes or generations, and can be gamed.
- Page text and listing titles are untrusted third-party content and can carry
  prompt injection.
- The Tavily and Exa adapters are tested against documented response shapes,
  not the live services.
- The comparison above is not an accuracy guarantee. See
  [docs/development.md](docs/development.md) for what the evals can show.

## Documentation

| Page | Covers |
|---|---|
| [Web search](docs/web-search.md) | Routes, yearly limits, fallback and page reading |
| [Product search](docs/product-search.md) | Matching rules, trusted sellers, refusals |
| [Sources and costs](docs/sources.md) | Keys, billing, optional LLM features |
| [Configuration](docs/configuration.md) | Config file and environment variables |
| [Privacy](docs/privacy.md) | What leaves your machine and what is kept |
| [Development](docs/development.md) | Layout, tests, evals |

## Development

```sh
python -m venv .venv
.venv/bin/pip install -e '.[dev,pro]'
cd tests && ../.venv/bin/python -m unittest   # offline, no keys needed
cd .. && .venv/bin/ruff check .
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and
[CHANGELOG.md](CHANGELOG.md).

## Licence

MIT. See [LICENSE](LICENSE). Third-party results keep their own terms; Stack
Exchange content is CC BY-SA and Open-Meteo data is CC BY 4.0.
