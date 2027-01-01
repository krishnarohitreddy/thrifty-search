# Publishing

Steps for the maintainer. Nothing here has been published or submitted yet,
and each step needs the maintainer's own logins.

Until the first release is on PyPI, no committed file should tell users to
install `thrifty-search` from PyPI: the name is unclaimed, so anyone could
register it.

## 1. Set up Trusted Publishing (once)

1. Check the name is still free: <https://pypi.org/project/thrifty-search/>
   should not exist.
2. On PyPI, signed in with two-factor authentication, open
   [Publishing](https://pypi.org/manage/account/publishing/) and add a pending
   GitHub publisher: project `thrifty-search`, owner `krishnarohitreddy`,
   repository `thrifty-search`, workflow `release.yml`, environment `pypi`.
   A pending publisher does not reserve the name, so release soon afterwards.
3. On GitHub, under Settings, Environments, create `pypi` and add yourself as
   a required reviewer.

No API token is needed or should be stored.

## 2. Release

1. Set the version in `pyproject.toml`, `src/thrifty_search/__init__.py` and
   `server.json`, and date the section in `CHANGELOG.md`.
2. In `README.md`, cut the status line to `Status: alpha.` (the PyPI page shows
   the README as it was at release time). Do not add PyPI install lines yet.
3. Merge to `main`, then publish a GitHub release with the tag `v<version>`,
   for example `v0.1.0`. This alone starts
   `.github/workflows/release.yml`; approve the `pypi` environment when asked.
4. Check the published package in a throwaway home:

   ```sh
   HOME="$(mktemp -d)" sh -c \
     'uvx --from "thrifty-search[browser]" thrifty-search --version'
   ```

   Also check that the links on the PyPI page work.

A version can be uploaded only once. To fix a bad release, yank it on PyPI and
release a higher version.

## 3. Add the PyPI install line (after step 2 succeeds)

Put this first under `## Install` in `README.md`, keeping the clone and
`./setup.sh` route below it:

```sh
pip install thrifty-search
claude mcp add --scope user thrifty-search -- thrifty-search
```

Say next to it that `pipx install thrifty-search` or
`uv tool install thrifty-search` is needed where the system Python refuses
`pip install`, and that this route leaves out the browser (use
`thrifty-search[browser]`, then `thrifty-search install-browser`) and does not
turn off Claude's built-in web search.

## 4. Official MCP registry

The registry checks that the PyPI package exists and that its README holds the
`mcp-name:` comment, which `README.md` already has.

1. Add this `packages` entry to `server.json`, with `version` set to the
   released version:

   ```json
   {
     "packages": [
       {
         "environmentVariables": [
           {
             "description": "Optional. Google results for web search and Google Shopping for product search. Recommended for best results.",
             "format": "string",
             "isRequired": false,
             "isSecret": true,
             "name": "SERPER_API_KEY"
           },
           {
             "description": "Optional. Adds Brave as an extra web search source.",
             "format": "string",
             "isRequired": false,
             "isSecret": true,
             "name": "BRAVE_API_KEY"
           },
           {
             "description": "Optional. Adds Tavily as an extra web search source.",
             "format": "string",
             "isRequired": false,
             "isSecret": true,
             "name": "TAVILY_API_KEY"
           },
           {
             "description": "Optional. Adds Exa as an extra web search source.",
             "format": "string",
             "isRequired": false,
             "isSecret": true,
             "name": "EXA_API_KEY"
           }
         ],
         "identifier": "thrifty-search",
         "registryBaseUrl": "https://pypi.org",
         "registryType": "pypi",
         "runtimeHint": "uvx",
         "transport": {
           "type": "stdio"
         },
         "version": "0.1.0"
       }
     ]
   }
   ```

2. Install the publisher (`brew install mcp-publisher`, or see the
   [quickstart](https://github.com/modelcontextprotocol/registry/blob/main/docs/modelcontextprotocol-io/quickstart.mdx)),
   then from the repository root:

   ```sh
   mcp-publisher login github
   mcp-publisher publish
   ```

3. Check the listing:
   <https://registry.modelcontextprotocol.io/v0.1/servers?search=thrifty-search>.
   Then commit the updated `server.json`.

## 5. Glama

Sign in at <https://glama.ai/mcp/servers>, use **Add Server** with the
repository URL, and claim the listing; `glama.json` names the maintainer. This
does not depend on PyPI.

## 6. Smithery

`smithery.yaml` was removed. It configured hosting and launch through the
Smithery CLI, and Smithery [shut down](https://smithery.ai/future) its CLI,
SDKs, API and accounts on October 31, 2026. No way to submit a local stdio
server was found. If smithery.ai offers one again, follow its current
instructions.

## 7. Link the listings

Once each listing is live, check its name, description and install
instructions, then link it from `README.md`.
