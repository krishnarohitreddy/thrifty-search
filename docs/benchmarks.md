# Benchmarks

Two separate benchmarks. Web-search figures say nothing about product search,
and the other way round.

## Web search: run it yourself

From a fresh clone (Python 3.11+):

```sh
./benchmark.sh
```

The first run creates `./.venv` and installs the package from the clone
(`pip install -e .` — the package is not on PyPI). It then
asks the same questions of `web_search` and of a baseline, and prints found
rate, median tokens and the ids each side missed.

| Option | Effect |
|---|---|
| `--keyless` | ignore every search key; spends nothing |
| `--questions holdout` | 60 questions the engine was not tuned on |
| `--limit N` | only the first N questions |
| `--max-credits N` | Serper cap, default 300 |
| `--out FILE` | save per-question rows (third-party text: do not commit) |

**Questions.** The default, `fair50`, is 50 ids (`FAIR50` in
[`run_accuracy_eval.py`](../eval/run_accuracy_eval.py)) from
[`batch_questions_1_275.json`](../tests/batch_questions_1_275.json), each with
the expected words fixed in advance. The engine was developed against that
pool, so use `holdout`
([`holdout_questions.json`](../eval/holdout_questions.json)) for unseen ones.

**Measures.** *Found* means the expected words appear: in the returned records
for Thrifty Search, anywhere in the text for the baseline, which favours the
baseline. It does not show the answer is right. *Tokens* are characters / 4.

**Baseline.** One search as asked, then the top 3 result pages (up to 20,000
characters each; pages robots.txt disallows are skipped). It is a script, not
an agent's built-in browsing, so its figures differ from the browsing figures
in [why-thrifty-search.md](why-thrifty-search.md).

**Without a key** it runs, but both sides search Bing (and Wikipedia) instead
of Google: expect a lower found rate and run-to-run variation, and no Serper
baseline. With `SERPER_API_KEY` set, the baseline is a Google search and other
keys you have set are used by Thrifty Search too.

**What leaves your machine.** Your search calls and the requests for result
pages and their robots.txt. The script turns off the blocklist downloads, Quad9
lookups and any model calls, ignores your config file, and deletes its cache
and log when it ends.

One run on 2027-01-01, `--keyless`, `fair50`:

| | Found | Found rate | Median tokens |
|---|---|---|---|
| Thrifty Search | 40/50 | 80.0% | 967 |
| Regular search | 20/50 | 40.0% | 5,568 |

The low baseline reflects what free Bing returned to this script that day, not
what an agent with a browser would find. A keyed run of the first 10 questions
the same day: 10/10 both, 588 against 6,128 median tokens (30 credits). The full
keyed run has not been made with this script.

## Product search only

The 50 questions in
[`product_questions.json`](../eval/product_questions.json) (40 named products,
10 "best X under $N"), none of them in `eval/products.json`. Two runs,
both 2027-01-01: the original benchmark, then a stricter validation that
replaced its price check. The validation's figures are the ones that
stand. An ordinary-web-search baseline, judged by the same strict rules,
is set against them at the end of the section.

### The first run, and why its price check was replaced

The original benchmark (`run_product_benchmark.py`, Serper key) found a
price for 31 of 50 questions and refused 19. Its price check, though, never
visited the listing a price came from: it guessed the seller's domain,
searched that site again, read whatever page came back, and compared the
claim against the price on that page *closest* to it. Only 5 of the 31
prices could be checked that way at all — 2 matched, 3 differed — and the
3 "differed" verdicts did not survive re-checking (below). "2 of 5
matched" measured the checker more than the engine, so the check was
rewritten rather than the numbers defended.

### The strict validation

`run_product_validation2.py` checks each price **on the pick's own
listing** — the listing the price actually came from:

- No closest-price shopping. If the pick's seller shows several different
  prices on the listing, the verdict is *unverifiable (ambiguous)*, never
  a match.
- Variant (size/capacity) and condition (new/refurbished/used) are recorded
  on both sides. *Match* requires the same variant **and** the same
  condition **and** an equal price; condition and variant mismatches are
  their own verdicts.
- Every unverifiable price carries its specific reason.

**With a Serper key** (Google Shopping path): 33 of 50 questions returned
a price; 17 were refused (ids 2, 8, 10, 11, 12, 16, 17, 18, 21, 24, 26,
28, 29, 32, 33, 35, 43). Keyed picks are **feed-verified**: checked against
the pick's own offer record in the Serper response behind its Google
Shopping URL, because Google's listing pages cannot be rendered from the
environment the run was made in. That proves the engine reported its
listing faithfully; it does not prove the seller's live page shows the
same price today — a weaker claim than page-verified, and labelled so.

| Keyed run, 33 prices | Count |
|---|---|
| Verified against their own listing record | 23 |
| — matched | 23 |
| — differed | 0 |
| Unverifiable | 10 |

Why the 10 could not be verified: the listing's own title does not state
the variant the question asked for (9: ids 9, 15, 20, 25, 27, 37, 39, 40,
45); several feed offers share the pick's seller and price, with no
catalog id to tell them apart (1: id 31).

**Without a key** (Bing Shopping fallback, 0 credits): 32 of 50 returned a
price. Keyless picks are **page-verified**: checked on the pick's own
listing page. 14 verified — 13 matched, 1 differed. 18 unverifiable:
the pick's seller is not among the offers on its own listing page (6),
the seller shows several different prices there (4), or no priced offers
could be extracted from the page (8).

The one *differs*, in either run: question 20 in the keyless run — the
engine quoted $599.00 for the Meta Quest 3 512GB; the offer on its own
listing page says $599.99, same variant, same condition. A real 99-cent
error in the keyless scrape.

Two questions the first run called wrong, restated precisely:

- **Question 20, keyed run:** the pick is Meta's own listing at $549.99
  and matches its listing record exactly — but the listing title states
  neither 512GB nor condition, so it is *unverifiable*, not confirmed as
  the new 512GB price. The first run's "$599.99 on the page" came from a
  different page found by re-searching. The suspicion survives; the proof
  of error does not.
- **Question 9 (Kindle Scribe 64GB):** the keyed pick ($549.99, Best Buy)
  matches its listing record; the title does not state 64GB, so the
  variant is unconfirmable. The first run compared against a $449.99 page
  found by re-searching Amazon; price history shows both figures were
  Amazon's own price within days (sale vs list). Not an engine error.

And one miss of a different kind: **question 38 asked for the YETI Rambler
at Target and was answered with Cabela's** ($30.00 — the price itself
verified). The seller constraint was ignored; no price verdict fixes that.

**Tokens.** The first run's median was 128 tokens, refusals included. The
validation runs did not re-measure tokens; their priced counts (33 and 32
of 50) differ from the first run's 31, so the medians are not comparable.

### Side by side: ordinary web search

The same 50 questions were also answered the ordinary way — one web
search per question, the first credible offer committed to as the answer —
and judged by the same strict rules: each answer's price checked against
the listing record it was taken from, *match* requiring the same variant
and the same condition, no closest-price shopping. It is a simulation of
ordinary web search by an agent, not a hosted model run.

| 50 questions | Thrifty Search, keyed | Thrifty Search, keyless | Ordinary web search |
|---|---|---|---|
| A price was returned | 33 | 32 | 49 |
| Prices verified | 23 (feed) | 14 (page) | 49 (listing record) |
| — matched | 23 | 13 | 44 |
| — differed | 0 | 1 | 0 |
| — condition-mismatch | 0 | 0 | 5 |
| Unverifiable | 10 | 18 | 0 |
| Median tokens per question | 128* | — | ≈4,400 (estimated) |

\* From the first benchmark run, refusals included; the validation runs
did not re-measure tokens. The baseline's figure is an estimate from the
text it consumed (search output plus pages opened, characters / 4).

Read it as a trade, not a rout. Ordinary search answers almost everything
— 49 of 50; it does not refuse — and most of its prices were exactly what
their listings said (44 of 49). Its failure mode is condition: 5 of its
49 prices were a used or refurbished unit's price presented as a plain
price (ids 4, 10, 11, 12, 24). On question 4, ordinary search's $101
headline for AirPods Max was a used eBay unit; the tool's $449 at Best
Buy verified as new. The tool's failure mode is the opposite: it refuses
(17 keyed) and leaves prices unverifiable (10 keyed, mostly listing
titles that do not state the variant) — on 22 questions ordinary search
produced a verified price where the keyed tool refused or could not be
verified. What the tool buys with those refusals is that every price it
did stand behind checked out, and none of its verified prices was a
used or refurbished unit in disguise.

### Every question, keyed validation run

| Id | Query | Claimed | Listing | Verdict |
|---|---|---|---|---|
| 1 | Sony WH-1000XM4 price | $182.99 (Target) | $182.99 | match |
| 2 | cheapest Bose QuietComfort 45 headphones | - | - | refused, no price |
| 3 | Sennheiser Momentum 4 Wireless price | $199.99 (Best Buy) | $199.99 | match |
| 4 | cheapest AirPods Max | $449.00 (Best Buy) | $449.00 | match |
| 5 | JBL Charge 5 speaker price | $119.95 (Best Buy) | $119.95 | match |
| 6 | Sonos Move 2 price | $499.00 (Sonos) | $499.00 | match |
| 7 | cheapest Garmin Venu 3 | $309.99 (Best Buy) | $309.99 | match |
| 8 | Apple Watch SE 2nd generation 40mm price | - | - | refused, no price |
| 9 | Kindle Scribe 64GB price | $549.99 (Best Buy) | $549.99 | unverifiable: the listing title does not state the variant the question asked for |
| 10 | iPad Air 11 inch M2 128GB cheapest | - | - | refused, no price |
| 11 | Samsung Galaxy S24 128GB unlocked price | - | - | refused, no price |
| 12 | Google Pixel 8a 128GB price | - | - | refused, no price |
| 13 | cheapest Logitech G502 X Plus mouse | $159.99 (Best Buy) | $159.99 | match |
| 14 | Keychron Q1 Pro keyboard price | $149.99 (Keychron.com) | $149.99 | match |
| 15 | LG C4 55 inch OLED TV price | $1,098.25 (Walmart) | $1,098.25 | unverifiable: the listing title does not state the variant the question asked for |
| 16 | cheapest Hisense U8N 65 inch TV | - | - | refused, no price |
| 17 | Dell S2722DGM monitor price | - | - | refused, no price |
| 18 | Chromecast with Google TV 4K price | - | - | refused, no price |
| 19 | cheapest Steam Deck OLED 512GB | $420.00 (Steel Collectibles) | $420.00 | match |
| 20 | Meta Quest 3 512GB price | $549.99 (Meta) | $549.99 | unverifiable: the listing title does not state the variant the question asked for |
| 21 | Insta360 X4 camera price | - | - | refused, no price |
| 22 | Fujifilm Instax Mini 12 price | $79.99 (Target) | $79.99 | match |
| 23 | Anker Soundcore Liberty 4 NC price | $99.99 (Best Buy) | $99.99 | match |
| 24 | cheapest Crucial P3 Plus 2TB SSD | - | - | refused, no price |
| 25 | Eero 6+ mesh router 3 pack price | $424.98 (NFM) | $424.98 | unverifiable: the listing title does not state the variant the question asked for |
| 26 | Ninja Creami NC301 price | - | - | refused, no price |
| 27 | Cosori Pro LE 5 quart air fryer price | $129.99 (Best Buy) | $129.99 | unverifiable: the listing title does not state the variant the question asked for |
| 28 | cheapest Cuisinart DCC-3200 coffee maker | - | - | refused, no price |
| 29 | Breville Barista Express BES870 at Best Buy | - | - | refused, no price |
| 30 | Nespresso Vertuo Next price | $89.00 (Walmart) | $89.00 | match |
| 31 | Dyson V15 Detect cordless vacuum price | $849.95 (Williams-Sonoma) | - | unverifiable: several feed offers share the pick's seller and price; no catalog id to tell them apart |
| 32 | cheapest Roborock Q5 robot vacuum | - | - | refused, no price |
| 33 | Coway AP-1512HH air purifier price | - | - | refused, no price |
| 34 | Oral-B iO Series 5 toothbrush price | $119.99 (Target) | $119.99 | match |
| 35 | DeWalt DCF887B impact driver price | - | - | refused, no price |
| 36 | LEGO 75355 X-wing Starfighter price | $277.96 (Walmart) | $277.96 | match |
| 37 | cheapest Hydro Flask 32 oz wide mouth bottle | $44.95 (DICK'S Sporting Goods) | $44.95 | unverifiable: the listing title does not state the variant the question asked for |
| 38 | YETI Rambler 30 oz tumbler at Target | $30.00 (Cabela's) | $30.00 | match |
| 39 | Lodge 6 quart enameled Dutch oven price | $110.90 (Home Depot) | $110.90 | unverifiable: the listing title does not state the variant the question asked for |
| 40 | Weber Original Kettle 22 inch charcoal grill price | $129.00 (Ace Hardware) | $129.00 | unverifiable: the listing title does not state the variant the question asked for |
| 41 | best wireless earbuds under $50 | $38.00 (Best Buy) | $38.00 | match |
| 42 | best air fryer under $100 | $79.00 (Walmart) | $79.00 | match |
| 43 | cheap robot vacuum under $200 | - | - | refused, no price |
| 44 | best mechanical keyboard under $100 | $39.99 (Best Buy) | $39.99 | match |
| 45 | best 27 inch monitor under $250 | $99.99 (Best Buy) | $99.99 | unverifiable: the listing title does not state the variant the question asked for |
| 46 | best electric kettle under $50 | $26.21 (Home Depot) | $26.21 | match |
| 47 | best bluetooth speaker under $100 | $22.99 (Target) | $22.99 | match |
| 48 | best 20000mAh power bank under $60 | $39.99 (Target) | $39.99 | match |
| 49 | best coffee grinder under $150 | $149.95 (Williams-Sonoma) | $149.95 | match |
| 50 | best office chair under $200 | $119.99 (IKEA) | $119.99 | match |

### Run it again

The original benchmark:

```sh
.venv/bin/python eval/run_product_benchmark.py --work /some/dir/outside/the/repo
.venv/bin/python eval/run_product_benchmark.py --work /that/dir --rescore
```

It needs `SERPER_API_KEY` and used about 180 credits (cap: `--max-credits`,
default 300).

The strict validation:

```sh
.venv/bin/python eval/run_product_validation2.py --work /some/dir/outside/the/repo
```

Without a key it runs the Bing path and spends nothing; the keyless run
above is its output. With `SERPER_API_KEY` set it runs the Google Shopping
path instead; the keyed run above used 100 credits (a cap of 200 is built
into the script). Rows are saved per question, so a re-run resumes where
it stopped.

Listings and prices change, so your figures will differ. The work
directories hold third-party responses and are not part of the repository.
