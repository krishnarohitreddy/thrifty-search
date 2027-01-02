<img src="https://raw.githubusercontent.com/krishnarohitreddy/thrifty-search/main/docs/images/logo.svg" alt="thrifty-search logo" width="96">

# thrifty-search

<!-- mcp-name: io.github.krishnarohitreddy/thrifty-search -->

Web search for Claude Code that reads the pages for you and hands back a few
short, sourced records. It runs on your machine and, with a Serper key, uses about
12 times fewer tokens.

[![CI](https://github.com/krishnarohitreddy/thrifty-search/actions/workflows/ci.yml/badge.svg)](https://github.com/krishnarohitreddy/thrifty-search/actions)
[![Licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](https://github.com/krishnarohitreddy/thrifty-search/blob/main/LICENSE)

Status: alpha, for macOS and Linux. Any
[MCP](https://modelcontextprotocol.io) client can use it.

![Animation: someone asks an assistant a question and it searches the web. A regular search prints a 6,557-token receipt, thrifty-search a 545-token one; then the product search results](https://raw.githubusercontent.com/krishnarohitreddy/thrifty-search/main/docs/images/token-receipt.gif)

*An animation of the measured web and
[product search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/benchmarks.md) results, not a screen recording.*

## Compared with regular search

| | With a Serper key | Without a key | Regular search |
|---|---|---|---|
| Median tokens per question | 545 | 758 | 6,557 |
| Expected answer found | 98% | 77% | 100% |

Start without a key; add a [Serper key](https://github.com/krishnarohitreddy/thrifty-search#add-a-serper-key-recommended)
(free to start) to find far more answers. What these medians assume:
[limitations](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/limitations.md).

- **Says when it does not know.** It refuses a price it cannot confirm, and a
  failed search says it failed.
- **Direct answers.** Weather, currency, stocks, scores, package versions and
  common US tax limits come from dedicated sources.
- **Local.** The server, cache and logs stay on your machine; queries still go
  to the search services ([privacy](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/privacy.md)).

## Install

You need Python 3.11 or newer and Claude Code.

```sh
pip install thrifty-search      # or: pipx install, uv tool install
claude mcp add --scope user thrifty-search -- thrifty-search
```

**Then turn off Claude's built-in web search**, or Claude may keep using it
instead. Add this to `~/.claude/settings.json`, merging it with what is there:

```json
{
  "permissions": {
    "deny": ["WebSearch"]
  }
}
```

Restart Claude Code and ask "Who designed the Sydney Opera House?" To get the
built-in search back, for example after uninstalling, remove `"WebSearch"` again.
To keep both, skip this step and say "use thrifty-search" when you want it.

**Or let a script do it all.** It also turns off the built-in search, and
downloads a browser for pages that need JavaScript, which the pip install does not
read (about 160 MB, 370 MB on disk). It needs [uv](https://docs.astral.sh/uv/) or
[pipx](https://pipx.pypa.io/), lists its changes and asks first.

```sh
git clone https://github.com/krishnarohitreddy/thrifty-search.git
cd thrifty-search
./setup.sh
```

Other clients, updating and uninstalling:
[installation](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md).

### Add a Serper key (recommended)

A key turns on Google results: 98% of answers found instead of 77%, and ranked
product picks.

1. **[Create a Serper account](https://serper.dev/signup).** It comes with 2,500
   free queries, enough for roughly 600 to 1,200 questions, and needs no credit
   card.
2. Copy the API key from your Serper dashboard.
3. Put it in place of `YOUR_KEY`, then restart Claude Code:

```sh
claude mcp remove --scope user thrifty-search
claude mcp add --scope user thrifty-search --env SERPER_API_KEY=YOUR_KEY -- thrifty-search
```

Installed from source? Run `SERPER_API_KEY=YOUR_KEY ./setup.sh --with-key`
instead. Either way the key is stored in plain text in Claude's config. Costs and
other clients: [Serper key guide](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md#add-a-serper-key).

## Tools

Claude picks the tool; you just ask.

| Tool | What it does |
|---|---|
| [`web_search`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/web-search.md) | Answers from a few short records instead of raw pages |
| [`product_search`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/product-search.md) | A US price or up to 3 picks, or a refusal. Basic for now; a better, faster version is coming |
| [`read_page`](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/read-page.md) | The relevant part of one page |
| `cache_stats` | What is cached, and for how long |

**Check price, seller and condition before you buy:** shopping sellers are not
verified.

See your searches and the tokens saved with `thrifty-search report`. Report a
problem from that page or with `thrifty-search feedback`; both open a **public**
GitHub issue that you edit first.

## Documentation

- **Use it:** [installation](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/installation.md) ·
  [configuration](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/configuration.md) ·
  [sources and costs](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/sources.md) ·
  [usage report](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/usage-report.md) ·
  [feedback](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/feedback.md)
- **Trust it:** [why Thrifty Search](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/why-thrifty-search.md) ·
  [benchmarks](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/benchmarks.md) ·
  [limitations](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/limitations.md) ·
  [privacy](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/privacy.md) ·
  [dangerous sites](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/safety.md)
- **Work on it:** [development](https://github.com/krishnarohitreddy/thrifty-search/blob/main/docs/development.md) ·
  [contributing](https://github.com/krishnarohitreddy/thrifty-search/blob/main/CONTRIBUTING.md) ·
  [security](https://github.com/krishnarohitreddy/thrifty-search/blob/main/SECURITY.md) ·
  [changelog](https://github.com/krishnarohitreddy/thrifty-search/blob/main/CHANGELOG.md)

## Licence

MIT. See [LICENSE](https://github.com/krishnarohitreddy/thrifty-search/blob/main/LICENSE). Third-party results keep their own terms; Stack
Exchange content is CC BY-SA and Open-Meteo data is CC BY 4.0.
