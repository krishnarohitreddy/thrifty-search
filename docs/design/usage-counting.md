# Design note: counting usage

Status: **proposal. Nothing is built. It needs the maintainer's agreement
first** ([discussion 7](https://github.com/krishnarohitreddy/thrifty-search/discussions/7)).

The question to answer: how many active installs this week?

## Options

| Option | Tells us | Does not tell us | Cost |
|---|---|---|---|
| A. Public signals: GitHub clones and stars, PyPI downloads once published, registry install counts where one publishes them | interest and rough trend | active installs; downloads and clones include CI, mirrors and updates | none; nothing new leaves users' machines |
| B. Anonymous ping, opt-in | weekly active installs among those who opted in | anything about the rest | an endpoint to run, a privacy commitment, tests |
| C. Anonymous ping, on by default with an off switch | a much fuller count | installs that switch it off or are offline | as B, and it ends the "no telemetry" statement for everyone |

GitHub keeps clone traffic for only 14 days and shows it to those with push
access, so A needs the numbers noted down at least every two weeks. The project
is not on PyPI yet. I have not checked which MCP registries publish counts.

## Recommendation

A now, then B.

- Start noting the public signals weekly. It needs no code in the package.
- A alone cannot meet the acceptance test, so add the opt-in ping when there
  are users to ask. Publish the result as "opted-in weekly active installs", a
  lower bound.
- Not C: the project promises no server and no telemetry, and a tool that
  handles queries has more to lose from broken trust than it gains from a
  better count.

## Exact fields

One JSON object, sent with HTTPS `POST`. Nothing else, and no optional fields.

| Field | Example | Notes |
|---|---|---|
| `schema` | `1` | payload version |
| `install_id` | `"6f1c..."` | random UUID made at opt-in, not derived from the machine or user |
| `week` | `"2027-W01"` | ISO week (UTC) of this ping; receiving it means "active this week" |
| `version` | `"0.1.0"` | thrifty-search version |
| `os` | `"darwin"` | `darwin`, `linux` or `other` |
| `counts_week` | `"2026-W52"` | the last earlier week with calls, or `null` |
| `searches` | `{"web_search": 41, "product_search": 3, "read_page": 7}` | totals for `counts_week` |

No queries, URLs, results, errors, key names, tier, host name or finer
timestamps.

- Sent at most once a week, on the first tool call of that week, in the
  background with a short timeout. A failure is ignored and never delays or
  breaks a search.
- The counts come from a small counter file in the state directory, written
  only while opted in, so they do not depend on the request log.

## Where they land

A single endpoint owned by the maintainer. Suggested: a Cloudflare Worker
writing to a D1 table (check the current free limits).

- Store only the fields above and the received date. Do not store or log IP
  addresses or headers. The host still sees the IP address; `docs/privacy.md`
  must say so.
- Reject unknown fields and oversized bodies; one row per `install_id` and
  `week`.
- Delete rows after 13 weeks; keep only weekly totals.
- The endpoint cannot authenticate anyone, so the count can be inflated. Treat
  it as indicative.
- The Worker's source is committed to the repository so users can check it.

Rejected: a third-party analytics service, which adds another party and
collects more than these fields by default.

The answer to the question is then the number of distinct `install_id` values
for the week.

## Off switch

Off until the user turns it on.

```sh
thrifty-search telemetry on | off | status
```

- `on` prints the exact payload and where it goes, then asks to confirm.
  `status` prints the state and the next payload.
- `off` deletes the id and the counter file. Turning it on again makes a new id.
- `THRIFTY_SEARCH_TELEMETRY=0` or `DO_NOT_TRACK=1` overrides everything.
- Never enabled by `./setup.sh` without a separate question, defaulting to no.

Required tests before release: nothing is sent or written by default, after
`off`, or with either variable set; the payload has exactly the fields above;
an unreachable endpoint does not affect a search.

## Decisions for the maintainer

1. Agree to A now and B later, or stay with A only.
2. Opt-in (recommended) or on by default.
3. Who hosts the endpoint, and on which account and domain.
4. Whether 13 weeks of retention is right.

Before release, `docs/privacy.md` must list the fields and the endpoint, and
drop its "no telemetry" sentence.
