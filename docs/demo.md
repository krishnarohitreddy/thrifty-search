# Recording the demo

There is no recording yet. It has to show real output, and asking Claude a
question needs a signed-in session, so the maintainer records it with
`scripts/record_demo.sh`. The script has not been run end to end with a
signed-in Claude Code.

It installs into a temporary home under `/tmp`, from a fresh clone of your
committed files, so your own settings, history and folder names are not used.
`claude -p` prints only the reply, so no account banner appears.

1. Have [asciinema](https://docs.asciinema.org/) and
   [agg](https://docs.asciinema.org/manual/agg/) ready.
2. Prepare, then run the command the script prints: sign in, trust the folder
   (otherwise `claude mcp list` does not check the server) and `/exit`. This
   happens before the recording starts. If the temporary home cannot keep a
   sign-in, export `ANTHROPIC_API_KEY` instead; it is passed on without being
   printed.

   ```sh
   scripts/record_demo.sh prepare
   ```

3. Optionally export `SERPER_API_KEY`. Without it a product search can refuse.
   With it the script stores the key in the temporary home and the setup
   output says so, without showing the key.
4. Record, with the folder from step 2:

   ```sh
   asciinema rec --idle-time-limit 2 \
     -c "scripts/record_demo.sh run /tmp/thrifty-demo.XXXXXX" demo.cast
   agg demo.cast docs/images/demo.gif
   ```

5. Before committing, watch it all. It should be about 60 seconds, show both
   searches, end the web search with a `Thrifty Search tokens (estimate)` line, and show
   no key, email address, account name or home path. The product search has
   that line only if it opened pages; Serper prices and refusals have none. Never edit the output; record again.
   Keep the GIF small, a few MB at most.
6. Add it under the title in `README.md`, using the full address so that it
   also shows on PyPI:

   ```md
   ![Demo: setup, one web search and one product search](https://raw.githubusercontent.com/krishnarohitreddy/thrifty-search/main/docs/images/demo.gif)
   ```

7. Delete the temporary folder: it holds your sign-in and any stored key.
