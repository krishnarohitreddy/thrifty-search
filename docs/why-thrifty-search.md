# Why Thrifty Search

The README covers what this server does and how to install it.
This page is the *why*. The server has two tools — **web search**
and **product search** — and this page keeps them separate.
Part 1 is web search, and it holds all the measured evidence.
Part 2 is product search, which is backed differently, and says so.

## Part 1 — Web search

### The problem

Browsing hands your token budget — and the reliability of the answer —
to whatever the web returns:

- **You pay for whole pages.** Navigation, ads, and boilerplate,
  to reach one or two facts.
- **The cost is unpredictable.** No budget you can set, no ceiling
  you can enforce.
- **Nothing is checked.** Decoy links, wrong-item records, and
  contradictory values reach your model as-is — and it picks something.
- **No honest "I don't know."** Weak results still get answered from,
  confidently.

```mermaid
flowchart LR
    subgraph B["Normal browsing"]
        A1[Agent asks] --> A2[Opens whole pages]
        A2 --> A3["~9,742 tokens<br/>unverified"]
    end
    subgraph T["With Thrifty Search"]
        B1[Agent asks] --> B2[Thrifty Search]
        B2 --> B3["~736 tokens<br/>shaped + validated"]
    end
```

### How one search works

```mermaid
flowchart LR
    Q[Question] --> F[Fan out to sources]
    F --> S[Shape into records]
    S --> V{Deterministic<br/>validation}
    V -->|passes| A[Answer,<br/>under budget]
    V -->|nothing reliable| R[Structured refusal]
    R --> FB[Agent falls back to its<br/>built-in web search]
```

- **A fixed budget.** 800 tokens by default, enforced by code.
  You know the most a search can cost before you run it.
- **Validation, not judgement.** Links are decoded to their real
  destination and rejected if it doesn't match the claimed identity.
  Wrong-item records are excluded. Conflicting values are dropped,
  not guessed.
- **A refusal instead of a guess.** "No reliable result" is a
  different, visible response — and it is the signal for the calling
  agent to fall back to its normal web search.
- **Freshness you can see.** Every record carries when it was
  retrieved; repeat questions are served from cache.
- **Model help, on a leash (Pro tier).** A small model may *propose*
  repairs and extractions; deterministic checks decide what is
  admitted. The Core tier uses no model at all.

### The evidence — web search

Every number in this section is from web-search benchmarks.
Product search is measured separately, in Part 2.

![Median tokens per question: browsing 9,742 vs Thrifty Search 736](images/tokens-per-question.svg)

| | Result (275-question benchmark) | Median tokens | Model cost per question |
|---|---|---|---|
| Built-in browsing | 99.3% | 9,742 | — |
| Thrifty Search — Core | 85.8% | 715 | $0 |
| Thrifty Search — Pro | 92.0% | 725 | ≈ $0.008 |

- **What the table measures.** Core's 85.8% and Pro's 92.0% are strict
  accuracy on the 275-question benchmark — the expected answer,
  mechanically scored. Browsing's 99.3% is answer presence — an
  answer came back.
- **Found rate is a different measure.** With a Serper key, Thrifty
  Search finds the expected answer **98%** of the time, against 100%
  for regular search on easy factual questions (the README's token
  comparison; 545 median tokens with the key, 758 without).
- **13.2× fewer tokens — on the search step only** (736 vs 9,742,
  50 paired questions, both sides captured and counted in full).
- **Why the README says 6,557 against 545.** It is a different test. The
  README's regular search is a script that runs one Google search and reads the
  top 3 pages; the 9,742 here is an assistant's built-in browsing. The
  questions differ too, so compare figures only within one test.
- Benchmark: 275 questions, expected answers fixed in advance,
  mechanical scoring. Method written up in two papers under review
  at IEEE COMPSAC 2027 and IEEE BigDataService 2027.

![One week of real agent use: 350 calls, about 84% of web-payload tokens avoidable, about 1.2 million tokens avoided](images/one-week.svg)

### The honest limit — web search

Browsing still wins — but how much depends on the measure. On **found
rate**, Thrifty Search with a Serper key is at **98%**, against 100%
for regular search, a gap of about 2 points on easy factual questions; expect more
on hard ones. On **strict accuracy**,
browsing's 99.3% answer presence still beats Pro's 92.0%. Thrifty
Search does not claim to find more. It claims the search step
should have a **known cost, a shaped result with provenance, and
checks that refuse rather than guess**. If your agent searches all
day, that is the trade that matters.

## Part 2 — Product search

The same discipline, applied to prices. Instead of raw listing
pages, you get a shaped price record:

- **Provenance on every price.** One price from a fixed list of
  trusted sellers, with up to 2 alternatives — or up to 3 ranked
  picks when you name a kind of product instead of a model.
- **Identity checks.** Brand, model, size and variant must match
  the listing title. Accessories, bundles, used items and the
  wrong model are rejected — an accessory is not the product.
- **Outlier prices are rejected.** A price below 0.6× the typical
  price, with no other seller near it, is treated as implausible
  and refused — not passed through as a bargain.
- **A refusal instead of a bad price.** Ask something too vague
  to price — "cheapest one" — and the answer is a refusal,
  not a number.
- **Same budget.** The answer is a small record, not a page
  dump, so product search stays inside the same token budget
  as web search.

### What backs this — product search only

Measured on 2027-01-01 over 50 questions (40 named products, 10 "best X
under $N"). Every price was checked on the listing it came from — never
against the closest price on some other page. These figures are for
product search alone and are not comparable with Part 1.

| 50 questions | Thrifty Search (keyed) | Thrifty Search (no key) | Ordinary web search |
|---|---|---|---|
| A price was returned | 33 | 32 | 49 |
| Checked on their own listing | 23 | 14 | 49 |
| — price matched | 23 | 13 | 44 |
| — price differed | 0 | 1 | 0 |
| — used/refurb price shown as plain | 0 | 0 | 5 |
| Could not be checked | 10 | 18 | 0 |
| Median tokens | 128* | — | ≈4,400 (estimated) |

Read it with its caveats:

- **Keyed checks are feed-verified**: the price was compared with the
  listing record in the shopping response behind the pick — proof the
  engine reported its listing faithfully, not that the seller's live
  page shows the same price today. No-key checks are page-verified,
  against the listing page itself.
- **"Could not be checked" is mostly missing words, not wrong prices**:
  9 of the 10 keyed cases are listings whose title never states the
  size or capacity the question asked for, so the variant can be
  confirmed neither way.
- **Ordinary search answers more, and slips differently.** It returned
  a price for 49 of 50 — but 5 of those prices belonged to used or
  refurbished units, presented as plain prices. Thrifty Search refuses
  instead: 17 of 50 keyed questions got no price at all.
- One verified miss of another kind: asked for a tumbler **at Target**,
  it answered with Cabela's. The price was right; the seller was not.
- \*128 is the median from the first benchmark run, short refusals
  included; the validation runs did not re-measure tokens.

Method, every question's verdict, and how to re-run it:
[benchmarks.md](benchmarks.md). The rules themselves are in
[product-search.md](product-search.md).
