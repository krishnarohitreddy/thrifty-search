# Reading a page

`read_page(url, question="", token_budget=800)` returns the part of one page
that bears on the question.

## How it reads

1. A plain request, after checking `robots.txt`.
2. Headless Chromium, only if the page runs scripts, no product was found and
   one of these holds: it has under 600 characters of text, it is only a
   "enable JavaScript" style placeholder, or the question asks a price and none
   is there.
3. The browser is never used after a refusal (HTTP 202, 401, 402, 403, 406,
   412, 429, 498) or a bot check.

It waits until the visible text has been still for 2 seconds, at most about 10.
Content that arrives later, or only after scrolling or clicking, is missed.
Fetching and rendering share a 35 second deadline; parsing gets up to 8 more
and runs in its own process, which is killed if it overruns.

## The reply

| Field | Meaning |
|---|---|
| `content_is` | First on every reply: what follows is untrusted |
| `status` | `ok`, `blocked`, `disallowed`, `empty` or `error` |
| `via` | `plain` or `browser` |
| `products` | `name`, `price` (with the page's currency), and `was_price` |
| `more_products` | How many did not fit the budget |
| `text` | Matching passages |
| `notice` | Why it was not read, or what may be missing |

Only `ok` means the page was read. `disallowed` means `robots.txt` says no;
if `robots.txt` could not be read, the page is not requested and the status is
`error`. Successful reads are cached for 15 minutes and logged like the other
tools. A `robots.txt` over 512,000 characters or 10,000 directives counts as
unreadable.

Products are reported only when the page states them as data (schema.org
JSON-LD or microdata) or repeats one linked card layout at least three times.
A single product on a page without such data is not listed; its price may still
be in `text`. Bot checks and placeholders are recognised by their wording, so
some will be missed and returned as `ok`. A listed price can still be a member,
unit or "from" price, or an article's card that mentions money. Check the URL
before buying.

## Safety rules

The plain fetch resolves each host once, refuses it unless every address is
public, and connects to the address it checked, keeping the name for `Host` and
TLS. Every connection the browser makes, including scripts, data requests,
frames and redirects, goes through a proxy inside the server on `127.0.0.1`
that does the same and accepts only that browser's one-time password.

| Rule | Plain fetch | Browser |
|---|---|---|
| Public addresses only | checked, and connected to as checked | the same, for every connection |
| http and https only | yes | yes; WebSockets are closed, QUIC and direct WebRTC are off |
| Size cap | 2 MB after decompression; one layer of gzip or deflate | 15 MB down, 1 MB up, 3 MB of page, 400 requests |
| Memory | | 512 MB of JavaScript heap; stopped at 1.5 GB resident |
| Time cap | about 12 s, headers and `robots.txt` included | 25 s |
| `robots.txt` for the page | every redirect, before requesting | before navigating; see below |

Gaps, stated plainly:

- **Behind an HTTP(S) proxy** the proxy does the name lookup, so only the check
  before the request applies to the plain fetch.
- **Server redirects in the browser** are followed before `robots.txt` can be
  asked. The chain is checked afterwards and a disallowed page's content is
  thrown away, but it was requested.
- `robots.txt` applies to page addresses, not to the scripts and data a page
  loads. It is read with Python's parser, which may not apply `*` wildcards
  inside paths.
- A page's scripts run, and can send requests to public sites, as in any
  browser. Images, media and fonts are not loaded, and popups are closed.
- Memory is sampled once a second, so a sudden spike can pass the limit.

Chromium runs with its sandbox on, without GPU or 3D, with a fresh profile for
each read, no saved cookies, no downloads and no service workers.

Addresses with a password or a secret-looking query value (`token`, `key`,
`signature` and the like) are read but not cached, and are redacted in the log
and in the HTTP client's messages. The check goes by the parameter's name, so
it can miss one.

## Dangerous sites

Hosts on the blocklists or blocked by Quad9 are refused, for the address given,
each redirect and every browser request: [safety.md](safety.md).

## When the browser is not used

- Playwright or Chromium is not installed: the plain page is returned with a
  notice saying how to install it. `./setup.sh` does.
- An HTTP(S) proxy is configured: the browser path does not use it, so it is
  turned off.
- Chromium cannot start. On Linux it may need system libraries
  (`playwright install-deps`, which asks for root) or permission for its sandbox
  (some distributions restrict unprivileged user namespaces).

## Where the browser lives

`thrifty-search install-browser` (run by `./setup.sh`) downloads
chromium-headless-shell to `~/.local/share/thrifty-search/browsers` (under
`XDG_DATA_HOME` if it is an absolute path). Setup records the directory for
uninstall. It is separate from Playwright's shared cache, so
`thrifty-search uninstall` can delete it without touching other projects. If
that directory is absent, Playwright's usual location is used.

## Example: a store that refuses

It does not get round anything. The browser says it is headless Chromium
and thrifty-search, solves no bot checks, and reports `blocked`,
`disallowed` (robots.txt), `empty` or `error` instead of guessing. Many
large stores block it or disallow their search pages. On 2026-12-30,
Target's search page (`target.com/s/...`) rendered its frame but refused
the requests for products and prices (HTTP 435), so `read_page` reported
it as blocked.

Prices are read from the page layout and can be wrong; location, login
and membership prices are not covered.
