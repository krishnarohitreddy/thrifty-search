# Configuration

## Config file

Copy [`config.example.toml`](../config.example.toml), which lists every setting
with its default. The first file found wins:

1. `$THRIFTY_SEARCH_CONFIG`
2. `./thrifty-search.toml` (the server's working directory, which your MCP client
   chooses)
3. `thrifty-search.toml` in the source tree (editable or source runs)
4. `$XDG_CONFIG_HOME/thrifty-search/thrifty-search.toml`
   (default `~/.config/thrifty-search/thrifty-search.toml`)
5. `~/.thrifty-search.toml`

Built-in defaults are overridden by the file, and the file by environment
variables. A bad file or value logs a warning and falls back to the default.

`[sources] rotation` has no effect in the running server, which keeps engine
rotation off unless `THRIFTY_SEARCH_ROTATION=1`.

## Environment variables

### Keys

| Variable | Used for |
|---|---|
| `SERPER_API_KEY` | Serper web search and shopping |
| `BRAVE_API_KEY` | Brave web search |
| `THRIFTY_SEARCH_BRAVE_API_KEY` | Same; takes precedence over `BRAVE_API_KEY` |
| `TAVILY_API_KEY` | Tavily web search |
| `EXA_API_KEY` | Exa web search |
| `ANTHROPIC_API_KEY` | Pro tier |
| `URLHAUS_AUTH_KEY` | URLhaus malware list ([terms](safety.md#lists)) |
| `LLM_PLANNER_API_KEY`, `OPENAI_API_KEY` | LLM query planner (the first set wins) |

### Behaviour

| Variable | Default | Effect |
|---|---|---|
| `THRIFTY_SEARCH_TIER` | `core` | `pro` turns on the LLM assists |
| `LLM_ASSIST` | unset | `on` or `off`; overrides the tier |
| `LLM_ASSIST_LOG` | unset | JSONL file of assist token counts and estimated cost |
| `LLM_PLANNER_MODE` | `auto` | `auto`, `rules`, `llm` or `file` |
| `LLM_PLANNER_BASE_URL`, `OPENAI_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible endpoint |
| `LLM_PLANNER_MODEL` | `gpt-4o-mini` | Planner model |
| `LLM_PLANNER_PLANS_FILE` | `tests/offline_plans.json` in the source tree | Plans for `file` mode |
| `THRIFTY_SEARCH_DEADLINE_S` | `15` | Time budget for `web_search` |
| `THRIFTY_SEARCH_PRODUCT_DETAIL` | unset | `1` returns every product field |
| `THRIFTY_SEARCH_PRODUCT_RETRY` | on | `0` stops the second Google Shopping search (2 credits) after one that found no usable price |
| `THRIFTY_SEARCH_BLOCKLISTS` | config (on) | `0` turns off the downloaded blocklists |
| `THRIFTY_SEARCH_QUAD9` | config (on) | `0` turns off the Quad9 check |
| `THRIFTY_SEARCH_ROTATION` | off | `1` alternates the free engines |
| `THRIFTY_SEARCH_BING_INTERVAL` | `0.5` | Minimum seconds between Bing calls (rotation) |
| `THRIFTY_SEARCH_BRAVE_INTERVAL` | `0.5` | Same for Brave |

### Paths and transport

| Variable | Default | Effect |
|---|---|---|
| `THRIFTY_SEARCH_CONFIG` | unset | Config file |
| `XDG_CONFIG_HOME` | `~/.config` | Base of the per-user config path |
| `THRIFTY_SEARCH_HOME` | `~/.cache/thrifty-search` | State directory |
| `THRIFTY_SEARCH_CACHE_DIR` | state directory | Cache directory |
| `THRIFTY_SEARCH_LOG` | `requests.jsonl` in the state directory | Request log |
| `THRIFTY_SEARCH_LOG_MAX_DAYS` | `30` | Days of history kept in the request log |
| `THRIFTY_SEARCH_LOG_MAX_MB` | `5` | Size limit of the request log |
| `THRIFTY_SEARCH_TRACE` | `full` | `counts` (or `0`) keeps queries and addresses out of each call's [trace](usage-report.md#how-a-search-went) |
| `THRIFTY_SEARCH_CACHE_MAX_DAYS` | `7` | Age at which cache entries are deleted |
| `THRIFTY_SEARCH_CACHE_MAX_MB` | `100` | Size limit of the cache |
| `XDG_DATA_HOME` | `~/.local/share` | Base of the `read_page` browser directory |
| `THRIFTY_SEARCH_TRANSPORT` | `stdio` | `stdio` or `streamable-http` (also `--transport`) |

The HTTP transport has no authentication. Do not expose it to a network.

Standard proxy variables (`http_proxy`, `https_proxy`, `no_proxy`) are honoured
by the HTTP client.

## Setup

`./setup.sh` installs or updates the package with uv or pipx, registers the
server with Claude Code for your user, adds `WebSearch` to `permissions.deny` in
`~/.claude/settings.json` and a short note to `~/.claude/CLAUDE.md`
(use these search tools, and end answers with the estimated search tokens used and saved). It also
adds a `Stop` hook to that settings file that runs `thrifty-search log-reply`, so
the usage report can show the final answer under each question (see
[usage-report.md](usage-report.md#final-answers)). WebFetch stays on. It also installs Playwright and downloads headless Chromium for
[`read_page`](read-page.md). Edited files are backed up, `CLAUDE_CONFIG_DIR` is respected, and
running it again is safe.

`thrifty-search uninstall` removes what setup added (a package that was installed
before setup is left in place) and deletes the request log, report and cache
files and the Chromium setup downloaded. In a folder shared with other files only its own are deleted, and
symlinks are left alone. Settings and `CLAUDE.md` backups are kept.

| Option | Effect |
|---|---|
| `--yes` | Do not ask (also for uninstall) |
| `--with-key` | Store `SERPER_API_KEY` in Claude's config, **in plain text** |
| `--dry-run` | Only show what would change |

Without `--with-key` the key is read from the environment your MCP client runs
in. A key stored earlier is kept when you run setup again.
