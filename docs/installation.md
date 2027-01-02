# Installation

The [README](../README.md#install) covers the basic install:
`pip install thrifty-search`, the Claude Code one-liner, and the clone and
`./setup.sh` route. This page covers the rest: installing the command
yourself, other clients, updating and removing a manual install, and trying
the server without a client.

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
folder. To pass a key, add `--env SERPER_API_KEY="$SERPER_API_KEY"` before the
`--`.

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

## Uninstall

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
