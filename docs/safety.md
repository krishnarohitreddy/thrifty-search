# Refusing dangerous sites

Two checks run before a page is opened by `read_page` or by `web_search`'s page
fetching, and on every request the browser makes, redirects and subresources
included.

| Check | What leaves your machine | Applies to |
|---|---|---|
| Downloaded lists, matched locally | only the request for the list | page reading and search results |
| [Quad9](https://quad9.net) DNS-over-HTTPS | **the host name** of each page and request | page reading only |

The lists are checked first. A reply that is blocked says which list or service
listed the host. Listed hosts are also removed from search results, with a note.

## Lists

| List | Covers | Licence and terms | Needs |
|---|---|---|---|
| [Phishing.Database](https://github.com/Phishing-Database/Phishing.Database) (active domains) | phishing | MIT | nothing |
| [URLhaus](https://urlhaus.abuse.ch/api/) by abuse.ch | malware | [abuse.ch terms](https://abuse.ch/terms-of-use/): free under fair use for not-for-profit use; commercial use may need a subscription | your own `URLHAUS_AUTH_KEY` |

**URLhaus is off until you give it a key.** Since 2026-10-21 abuse.ch serves its
exports only with a free Auth-Key from <https://auth.abuse.ch/>. Put it in the
server's environment, for example in your MCP client's `env`, and check that
their terms fit your use. Without it, malware sites are caught only as far as
Quad9 knows them.

No list is shipped with thrifty-search. The server downloads them in the
background when it starts and about daily after that, into `blocklists/` in the
state directory (the phishing list is about 11 MB, 4 MB to download). No page
read waits for a download: until the first one finishes, only Quad9 applies. A
download that fails, is over 40 MB, does not parse as a list or has lost more
than half its entries is thrown away and the last good copy kept.
`thrifty-search uninstall` deletes them.

## Quad9

The server asks `https://dns.quad9.net/dns-query` about the host name only,
never the path or query. Names that look internal (no dot, `.local`, `.lan`,
`.internal` and the like) and hosts that do not resolve to public addresses are
not sent. Quad9 therefore sees which sites you read, from your IP address; see
their [privacy policy](https://quad9.net/service/privacy/). Turn it off if that
is not acceptable.

A block is an `NXDOMAIN` with no authority record and recursion not offered,
[which is how Quad9 marks it](https://docs.quad9.net/FAQs/); a domain that does
not exist carries one. Answers are remembered for an hour. A check waits at most
1.5 seconds, and after a failure none is made for a minute, so an unreachable
Quad9 does not slow reading: it **fails open**.

## Matching

Exact host names, ignoring `www.`. A listed `bad.example.net` does not block
`example.net`, and large shared platforms (Google Sites and Docs, GitHub,
`telegra.ph`, link shorteners, cloud storage and others) are never blocked
whole, because one bad page says nothing about the rest.

## What this does not catch

- Sites too new to be listed, which includes much phishing.
- A bad page on a shared platform, or behind a link shortener's own host.
- Other subdomains of a listed host, and path-level threats.
- Anything while a list is stale or missing, or Quad9 is unreachable.
- Scams, fake shops, misleading content and prompt injection. A page that
  passes is **not** known to be safe.

Lists also have false positives, popular sites included. Allow one with
`[safety] allow`, or switch a check off:

```toml
[safety]
blocklists = false   # or THRIFTY_SEARCH_BLOCKLISTS=0
quad9 = false        # or THRIFTY_SEARCH_QUAD9=0
allow = ["example.com"]
```
