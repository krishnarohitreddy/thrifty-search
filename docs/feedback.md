# Sending feedback

There are two ways. Both end in a GitHub issue form that you can still edit, and
nothing is filed until you press Submit there.

**GitHub issues are public**, and are filed under your GitHub account. Opening
the form already passes its text to github.com and keeps it in your browser
history. For a security problem use a
[private report](https://github.com/krishnarohitreddy/thrifty-search/security/advisories/new).

## From the report page

`thrifty-search report` opens a page of your searches with these links:

| Link | What it fills in |
|---|---|
| Send feedback | version, system and tier |
| Report this search | the same, and how that search went |
| Report with question and answer | the same, and the question and the answer stored in your log |

Write your message on GitHub, and remove anything you would rather not share.

## From a terminal

```sh
thrifty-search feedback
```

Or give the message up front with `-m "..."`. Run it yourself in a terminal: it
refuses to run without one, and there is no MCP tool, so your model cannot send
a report.

1. Write what happened, or what you wish it did.
2. Optionally pick one of your last 5 calls to describe. Its question and
   answer are left out unless you say yes to including them.
3. Read the report. Type `send`, `e` to edit it (`$VISUAL`, `$EDITOR`, else
   `vi`; a graphical editor needs its wait option, such as `code --wait`), or
   anything else to cancel. Cancelling sends nothing.

`send` opens your browser on the prefilled issue. Without a browser, the address
is printed instead.

## What a report contains

| Part | Contents |
|---|---|
| Title | `Feedback:` and the first 60 characters of your message, or the tool's name |
| Message | what you typed; from the report page, what you write on GitHub |
| Environment | thrifty-search version, OS name, release and processor type, Python version, tier |
| Usage, last 7 days (terminal only) | calls per tool, cache hits, tokens returned |
| One call (only if you pick one) | tool, time, tokens, cache hit, status, fallback codes, result counts, whether there was a notice, refusal or error |
| Question and answer (only if you choose them) | the question (for `read_page`, the address and question) and the stored answer, with its links; long ones are shortened |

Never included: log files or environment variables. The
tier is the one this command sees, which can differ from your MCP client's.

Text that looks like an API key, password or file path is replaced, also after
you edit. This is best effort and can miss things or remove too much, so read
the report before sending. A report too long for a web address is not sent
until you shorten it.
