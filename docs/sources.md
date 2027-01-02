# Sources and costs

Which source answers which question: [web-search.md](web-search.md).

## Keys and costs

| Source | Key | Calls |
|---|---|---|
| Serper | `SERPER_API_KEY` | 1 credit per web sub-query; 2 credits per shopping search, and a product question may take two |
| Brave | `BRAVE_API_KEY` | per sub-query, at Brave's price |
| Tavily | `TAVILY_API_KEY` | per sub-query, at Tavily's price |
| Exa | `EXA_API_KEY` | per sub-query, at Exa's price |

Each keyed source has a `[sources.<name>] enabled` switch. When one fails, the
free sources still answer.

`web_search` usually makes 2-4 sub-queries and calls **every** keyed source for
each, so four keys can mean 16 paid calls for one uncached question. Set only
the keys you want to pay for.

## Free sources

| Source | Key | Cost |
|---|---|---|
| Bing (scraped), DuckDuckGo (scraped, backup), Wikipedia | none | free |
| Open-Meteo, RSS news feeds, Frankfurter, endoflife.date, PyPI, npm, arXiv, CoinGecko, Stack Exchange | none | free, subject to each service's limits |
| Yahoo Finance, ESPN | none | free, **unofficial** endpoints |

## Optional LLM features

Both are billed to your own account.

- **Pro tier** (Claude Haiku 4.5): query repair, verbatim quote extraction and
  record ranking. Off by default. Install the `pro` extra, set
  `ANTHROPIC_API_KEY` and `THRIFTY_SEARCH_TIER=pro`.
- **Query planner** on an OpenAI-compatible endpoint. In the default `auto` mode
  it turns **on by itself** if `OPENAI_API_KEY` or `LLM_PLANNER_API_KEY` is set.
  `LLM_PLANNER_MODE=rules` prevents that.
