<img src="https://raw.githubusercontent.com/krishnarohitreddy/thrifty-search/main/docs/images/logo.svg" alt="thrifty-search logo" width="96">

# thrifty-search

<!-- mcp-name: io.github.krishnarohitreddy/thrifty-search -->

A local [MCP](https://modelcontextprotocol.io) server that gives an LLM an
efficient search engine: small structured records instead of raw pages, a
page reader, and a product price search that refuses when it cannot confirm
an offer. It runs on your machine, works without an API key, and can use
your own keys for better coverage.

[![CI](https://github.com/krishnarohitreddy/thrifty-search/actions/workflows/ci.yml/badge.svg)](https://github.com/krishnarohitreddy/thrifty-search/actions)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](https://github.com/krishnarohitreddy/thrifty-search/blob/main/LICENSE)

Status: alpha. Developed for macOS and Linux.

![Animation: a regular search prints a 6,557-token receipt, thrifty-search a 545-token one; then the product search results](https://raw.githubusercontent.com/krishnarohitreddy/thrifty-search/main/docs/images/token-receipt.gif)

*An animation of the measured web and
[product search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/benchmarks.md) results, not a screen recording.*

Product search is basic for now. **Coming soon:** a better, faster version.

## Compared with regular search

| | With a Serper key | Without a key | Regular search |
|---|---|---|---|
| Median tokens per question | 545 | 758 | 6,557 |
| Expected answer found | 98% | 77% | 100% |
| What you get back | short ranked records | short ranked records | search results and full page text |

With a Serper key, about 12 times fewer tokens and nearly as many answers
found. Without a key, fewer answers are found. What the numbers assume,
and what the server cannot do: [docs/limitations.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/limitations.md).

## Why use it

- **Fewer tokens.** Your model gets a few short records, not whole pages.
- **Says when it does not know.** A product search refuses instead of naming an
  unconfirmed price, and a failed search says it failed.
- **No key needed to start.** Free sources work out of the box; a Serper key
  finds far more answers (see
  [For better results](https://github.com/krishnarohitreddy/thrifty-search#for-better-results-add-your-own-key)).
- **Direct answers where possible.** Weather, currency, stock quotes, scores,
  package versions and common US tax limits come from dedicated sources.
- **Local.** The server, cache and logs stay on your machine. Queries still go
  to the search services (see [Privacy](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/privacy.md)).

**Contents:** [Install](https://github.com/krishnarohitreddy/thrifty-search#install) ·
[Tools](https://github.com/krishnarohitreddy/thrifty-search#tools) ·
[Web search](https://github.com/krishnarohitreddy/thrifty-search#web-search) ·
[Product search](https://github.com/krishnarohitreddy/thrifty-search#product-search) ·
[Reading a page](https://github.com/krishnarohitreddy/thrifty-search#reading-a-page) ·
[Usage report](https://github.com/krishnarohitreddy/thrifty-search#usage-report) ·
[Feedback](https://github.com/krishnarohitreddy/thrifty-search#feedback) ·
[Configuration](https://github.com/krishnarohitreddy/thrifty-search#configuration) ·
[Documentation](https://github.com/krishnarohitreddy/thrifty-search#documentation) ·
[Development](https://github.com/krishnarohitreddy/thrifty-search#development) ·
[Licence](https://github.com/krishnarohitreddy/thrifty-search#licence)

## Install

You need Python 3.11 or newer and Claude Code
([other clients](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md)).

```sh
pip install thrifty-search
claude mcp add --scope user thrifty-search -- thrifty-search
```

Where the system Python refuses `pip install`, use `pipx install
thrifty-search` or `uv tool install thrifty-search` instead. This route
leaves out the browser: for pages that need JavaScript, install
`thrifty-search[browser]` and run `thrifty-search install-browser`. It
does not turn off Claude's built-in web search. Restart Claude Code
afterwards.

Or install from source, which adds the browser and **turns off Claude's
built-in web search**, so searches go through thrifty-search. This route
needs [uv](https://docs.astral.sh/uv/) or
[pipx](https://pipx.pypa.io/):

```sh
git clone https://github.com/krishnarohitreddy/thrifty-search.git
cd thrifty-search
./setup.sh
```

It lists what it will change and asks once. It also installs Playwright and
a headless Chromium for `read_page`: about 160 MB to download (190 MB on
Linux) and 370 MB on disk. It registers the server with Claude Code.
Restart Claude Code afterwards.

Update a PyPI install with `pip install --upgrade thrifty-search` (or the
pipx or uv equivalent), a source install with `git pull && ./setup.sh`;
remove everything, including your local search history, with
`thrifty-search uninstall`. Other clients, manual installs and uninstall
detail:
[docs/installation.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md). Setup options are in
[Configuration](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/configuration.md#setup).

### For better results, add your own key

No key is needed to start; a key is only for better results. With
`SERPER_API_KEY` set, web search uses Google results and product search
can rank — in the comparison above, that is the difference between 77%
and 98% of answers found. Set it in your client's environment, or store
it with `./setup.sh --with-key`. Every key and setting:
[docs/configuration.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/configuration.md).

## Tools

| Tool | What it does |
|---|---|
| [`web_search(query, token_budget=800)`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/web-search.md) | Small structured records instead of raw pages. |
| [`product_search(query)`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/product-search.md) | A US price or up to 3 picks, or an explicit refusal. |
| [`read_page(url, question="", token_budget=800)`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/read-page.md) | The relevant part of one page, rendering JavaScript when needed. |
| `cache_stats()` | Cache entry counts and TTLs. |

## Web search

`web_search` sends each question to the source that fits it — dedicated
sources for weather, news, versions, packages, papers, prices and scores,
search engines for everything else — and returns a few records under a
token budget. If search fails or finds nothing relevant, it tries backup
sources and says so. Routes, fallbacks and an example reply:
[docs/web-search.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/web-search.md).

Before opening a page, the server checks its host against downloaded
phishing and malware lists and asks Quad9 about the host name:
[docs/safety.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/safety.md).

## Product search

Name a product for one price from a fixed trusted seller list, or a kind
of product for up to 3 ranked picks; otherwise an explicit refusal.
**Serper shopping sellers are not verified**, so check price, seller and
condition before buying. Matching rules, trusted sellers and refusals:
[docs/product-search.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/product-search.md).

## Reading a page

`read_page` fetches a page directly, and renders it in headless Chromium
when the plain fetch gives almost nothing. It reports `blocked`,
`disallowed`, `empty` or `error` instead of guessing; many large stores
block it. How it reads, safety rules and limits:
[docs/read-page.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/read-page.md).

## Usage report

`thrifty-search report` opens a local page showing, for each day, your
queries, their answers and the estimated tokens saved. Cleanup of the log
and cache is automatic. The page, its limits and the cleanup rules:
[docs/usage-report.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/usage-report.md).

## Feedback

Use the links on the `thrifty-search report` page, or run `thrifty-search
feedback`. Both open a prefilled GitHub issue that you can edit before you
submit it. Issues are public, and nothing is sent on its own. What a report
contains: [docs/feedback.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/feedback.md).

## Configuration

No configuration is needed. To change sources, routes, fallbacks, cache
times or the token budget, copy `config.example.toml` to
`thrifty-search.toml`, or point `THRIFTY_SEARCH_CONFIG` at a file. API
keys are read from environment variables only. Every setting:
[docs/configuration.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/configuration.md).

## Documentation

| Page | Covers |
|---|---|
| [Why Thrifty Search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/why-thrifty-search.md) | The problem with browsing, the measured results, and what it saves |
| [Installation](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md) | Manual installs, other clients, updating, uninstall |
| [Web search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/web-search.md) | Routes, yearly limits, fallback and page reading |
| [Product search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/product-search.md) | Matching rules, trusted sellers, refusals |
| [Reading a page](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/read-page.md) | Rendering, safety rules, limits |
| [Dangerous sites](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/safety.md) | Blocklists, Quad9, what is missed |
| [Sources and costs](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/sources.md) | Keys, billing, optional LLM features |
| [Configuration](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/configuration.md) | Config file and environment variables |
| [Usage report](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/usage-report.md) | The report page, cleanup, limits |
| [Feedback](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/feedback.md) | Reporting a problem or idea, and what is sent |
| [Privacy](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/privacy.md) | What leaves your machine and what is kept |
| [Limitations](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/limitations.md) | What the server cannot do; what the comparison assumes |
| [Benchmarks](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/benchmarks.md) | Run the web-search benchmark; product-search results |
| [Development](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/development.md) | Layout, tests, evals |

## Development

See [docs/development.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/development.md) for the layout and how to
run the tests. Also [CONTRIBUTING.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/CONTRIBUTING.md),
[SECURITY.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/SECURITY.md) and [CHANGELOG.md](https://github.com/krishnarohitreddy/thrifty-search/blob/main/CHANGELOG.md).

## Licence

MIT. See [LICENSE](https://github.com/krishnarohitreddy/thrifty-search/blob/main/LICENSE). Third-party results keep their own terms; Stack
Exchange content is CC BY-SA and Open-Meteo data is CC BY 4.0.
