# Installation

The [README](../README.md#install) covers the basic install:
`pip install thrifty-search`, the Claude Code one-liner, and the clone and
`./setup.sh` route. This page covers the rest: installing the command
yourself, other clients, adding a Serper key, updating and removing a manual
install, and trying the server without a client.

## Install the command yourself

From PyPI:

```sh
uv tool install thrifty-search      # or: pipx install thrifty-search
```

pipx uses the Python it runs on. If that is older than 3.11, name a newer
one: `pipx install --python python3.12 thrifty-search`

That installs no browser, so `read_page` reads plain pages only. For pages
that need JavaScript:

```sh
uv tool install 'thrifty-search[browser]'      # or: pipx install 'thrifty-search[browser]'
thrifty-search install-browser
```

To update, run `uv tool install --reinstall 'thrifty-search[browser]'` (or
`pipx install --force 'thrifty-search[browser]'`). Keep `[browser]` if you
installed with it: reinstalling without it removes Playwright. Then run
`thrifty-search install-browser` again, since a newer Playwright may need a
newer Chromium.

From a clone instead, replace the package name with the path:
`uv tool install .` and `uv tool install '.[browser]'`, and `git pull`
before reinstalling to update.

To remove it, run `uv tool uninstall thrifty-search` (or
`pipx uninstall thrifty-search`); this keeps the files in
`~/.cache/thrifty-search`. `thrifty-search uninstall` does not remove a
package you installed yourself, and says so. `thrifty-search --version` shows
what is installed. The server speaks MCP over stdio, so your client starts it
for you.

If your shell cannot find `thrifty-search`, run `uv tool update-shell` or
`pipx ensurepath` and open a new terminal.

## Connect a client

`./setup.sh` already registers the server with Claude Code. Desktop apps
may not see your shell's `PATH`, so in their config files replace
`/path/to/thrifty-search` with the output of `which thrifty-search`.

**Claude Code**

```sh
claude mcp add --scope user thrifty-search -- thrifty-search
```

`--scope user` makes it available in every project, not only the current
folder. To add a key, see [below](#add-a-serper-key).

Claude Code's built-in web search stays on, so add the
[note in the README](../README.md#install) that tells Claude to use thrifty-search
first. It goes in `~/.claude/CLAUDE.md` (or in `$CLAUDE_CONFIG_DIR`, if you set it).
The note is guidance, so Claude can still choose its own search.

To enforce it, add `"WebSearch"` to `permissions.deny` in
`~/.claude/settings.json`; `./setup.sh` does this for you. Claude then has no
backup when thrifty-search finds nothing or refuses a price. WebFetch, which reads
a page by its address, stays on either way.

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

Put keys in `env`, for example `{"SERPER_API_KEY": "..."}`. A client may
store them in plain text, so never commit that file.

## Add a Serper key

[Serper](https://serper.dev) sells Google search results by API. The key is
optional: it turns on Google results for `web_search`, and Google Shopping prices
and ranked picks for `product_search`.

1. [Create an account](https://serper.dev/signup). New accounts get 2,500 free
   queries without a credit card (as of January 2027).
2. Copy the API key from your Serper dashboard.
3. Give it to your client, with the key in place of `YOUR_KEY`:

| You use | Do this |
|---|---|
| Claude Code, installed with pip, pipx or uv | the two commands below |
| Claude Code, installed with `./setup.sh` | `SERPER_API_KEY=YOUR_KEY ./setup.sh --with-key`, in the clone |
| Claude Desktop or Cursor | `"env": {"SERPER_API_KEY": "YOUR_KEY"}` in the config file above |

```sh
claude mcp remove --scope user thrifty-search
claude mcp add --scope user thrifty-search --env SERPER_API_KEY=YOUR_KEY -- thrifty-search
```

The first command is needed because Claude Code does not change a server that is
already added. If it says there is no such server, carry on.

4. Restart the client. `claude mcp get thrifty-search` shows whether Claude Code
   has the key; it may print it.

**Keep the key private.** All of these store it in plain text on your machine, and
a typed command stays in your shell history. If it leaks, replace it in the Serper
dashboard.

**What it uses.** One credit for each search a question is split into, and two for
each shopping search. Cached repeats and questions answered by a dedicated source,
such as weather, use none. A question is usually split into 2 to 4 searches, so
2,500 queries cover roughly 600 to 1,200 of them ([sources and costs](sources.md)).
When the credits run out, the free sources still answer.

To stop using it, run the same two commands without the `--env` part.

## Uninstall

Changes you made yourself are yours to undo: delete the note from
`~/.claude/CLAUDE.md`, and remove `"WebSearch"` from `permissions.deny` if you added
it, or Claude Code is left without a web search. `thrifty-search uninstall` only
removes it when `./setup.sh` added it.

`thrifty-search uninstall` lists what it will remove, **including your
local search history** (log, report and cache), and asks once. It deletes
the Chromium in `~/.local/share/thrifty-search`; other Playwright
browsers, Linux system libraries and uv or pipx download caches are left.
What setup adds and how uninstall treats each piece:
[configuration.md](configuration.md#setup).

## Try it without a client

```sh
.venv/bin/python scripts/test_client.py   # needs the development install
```

This makes live requests, and uses any keys set.
