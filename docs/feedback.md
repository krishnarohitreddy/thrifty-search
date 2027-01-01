# Sending feedback

```sh
thrifty-search feedback
```

Or give the message up front with `-m "..."`. Run it yourself in a terminal: it
refuses to run without one, and there is no MCP tool, so your model cannot send
a report.

1. Write what happened, or what you wish it did.
2. Optionally pick one of your last 5 calls to describe. Its query text is a
   separate question, and is left out unless you say yes.
3. Read the report. Type `send`, `e` to edit it (`$VISUAL`, `$EDITOR`, else
   `vi`; a graphical editor needs its wait option, such as `code --wait`), or
   anything else to cancel. Cancelling sends nothing.

**GitHub issues are public**, and are filed under your GitHub account. `send`
opens your browser on a prefilled issue. That already passes the text to
github.com and keeps it in your browser history; the issue is created only when
you press Submit there. Without a browser, the address is printed instead.

## What a report contains

| Part | Contents |
|---|---|
| Title | `Feedback:` and the first 60 characters of your message |
| Message | what you typed |
| Environment | thrifty-search version, OS name, release and processor type, Python version, tier |
| Usage, last 7 days | calls per tool, cache hits, tokens returned |
| One call (only if you pick one) | tool, time, tokens, cache hit, status, fallback codes, result counts, whether there was a notice, refusal or error; the query only if you say so (for `read_page`, the address and question) |

Never included: answers, result links, log files or environment variables. The
tier is the one this command sees, which can differ from your MCP client's.

Text that looks like an API key, password or file path is replaced, also after
you edit. This is best effort and can miss things or remove too much, so read
the report before sending. A report too long for a web address is not sent
until you shorten it.
