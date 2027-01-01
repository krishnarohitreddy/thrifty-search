# Benchmarks

Two separate benchmarks. Web-search figures say nothing about product search,
and the other way round.

## Web search: run it yourself

From a fresh clone (Python 3.11+):

```sh
./benchmark.sh
```

The first run creates `./.venv` and installs the package from PyPI. It then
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

One run, 2027-01-01, with a Serper key, over the 50 questions in
[`product_questions.json`](../eval/product_questions.json) (40 named products,
10 "best X under $N"), none of them in `eval/products.json`.

| 50 questions | Thrifty Search | Regular search |
|---|---|---|
| A price was found | 31/50 | 50/50 |
| Right product, title check (of 31) | 23 | not measured |
| Right product, reviewed by hand (of 31) | 19 right, 6 wrong, 6 unconfirmed | not measured |
| Price matches the seller's page | 2 of 5 checked; 26 unverified | not measured |
| Median tokens | 128 | 3,417 |

Read these with care:

- **The two "found" figures are not equal tests.** Thrifty Search has to name
  one listing, and refused 19 times. The baseline counts if any dollar price
  (within budget) appears near the product's words in a few thousand tokens of
  text; it names no product, seller or price, so nothing else can be scored.
- Token medians include the 19 short refusals.
- **Title check:** the words written down for each question before the run.
  **Hand review** (by the AI assistant that ran it, not an independent person):
  wrong were 5 (a Wi-Fi variant), 6 (a bundle), 25, 27, 37 and 39; the title
  does not state the size or capacity for 9, 15, 20, 40, 45 and 48.
- **Price check:** the script looks for the product on the seller's own site
  and reads it with `read_page`, obeying robots.txt. Matched: 15 and 50.
  Differed: 9 (said $549.99, page $449.99), 20 (said $549.99, page $599.99)
  and 39 (said $79.90, page $116.27 for the enameled oven actually asked for).
  Some of these are listing or comparison pages, not the exact offer, and
  prices move.

Why 26 prices could not be checked:

| Reason | Count |
|---|---|
| request failed | 8 |
| blocked by the site | 5 |
| page gave only a placeholder | 3 |
| robots.txt disallows it | 1 |
| page read, no price for the product | 6 |
| no page found on the seller's site | 3 |

Question 38 asked for Target and was answered with Bass Pro Shops.

### Every miss by the script

| Id | Question | What happened |
|---|---|---|
| 2 | cheapest Bose QuietComfort 45 headphones | refused, no price |
| 8 | Apple Watch SE 2nd generation 40mm price | refused, no price |
| 9 | Kindle Scribe 64GB price | title does not state the size asked for |
| 10 | iPad Air 11 inch M2 128GB cheapest | refused, no price |
| 11 | Samsung Galaxy S24 128GB unlocked price | refused, no price |
| 12 | Google Pixel 8a 128GB price | refused, no price |
| 15 | LG C4 55 inch OLED TV price | title does not state the size asked for |
| 16 | cheapest Hisense U8N 65 inch TV | refused, no price |
| 17 | Dell S2722DGM monitor price | refused, no price |
| 18 | Chromecast with Google TV 4K price | refused, no price |
| 19 | cheapest Steam Deck OLED 512GB | refused, no price |
| 20 | Meta Quest 3 512GB price | title does not state the size asked for |
| 21 | Insta360 X4 camera price | refused, no price |
| 24 | cheapest Crucial P3 Plus 2TB SSD | refused, no price |
| 25 | Eero 6+ mesh router 3 pack price | wrong product: eero Pro 6E Mesh Wi-Fi 6E Router with Pro 7 Mesh Wi-Fi 7 System in |
| 26 | Ninja Creami NC301 price | refused, no price |
| 27 | Cosori Pro LE 5 quart air fryer price | wrong product: Cosori TurboBlaze Smart Air Fryer |
| 28 | cheapest Cuisinart DCC-3200 coffee maker | refused, no price |
| 29 | Breville Barista Express BES870 at Best Buy | refused, no price |
| 32 | cheapest Roborock Q5 robot vacuum | refused, no price |
| 33 | Coway AP-1512HH air purifier price | refused, no price |
| 34 | Oral-B iO Series 5 toothbrush price | refused, no price |
| 35 | DeWalt DCF887B impact driver price | refused, no price |
| 37 | cheapest Hydro Flask 32 oz wide mouth bottle | wrong product: 12 Custom Hydro Flask Wide Mouth With Flex Straw Cap 32 oz |
| 39 | Lodge 6 quart enameled Dutch oven price | wrong product: Cast Iron Camp Dutch Oven Lodge |
| 40 | Weber Original Kettle 22 inch charcoal grill price | title does not state the size asked for |
| 43 | cheap robot vacuum under $200 | refused, no price |

### Run it again

```sh
.venv/bin/python eval/run_product_benchmark.py --work /some/dir/outside/the/repo
.venv/bin/python eval/run_product_benchmark.py --work /that/dir --rescore
```

It needs `SERPER_API_KEY` and used about 180 credits (cap: `--max-credits`,
default 300). Listings and prices change, so your figures will differ. The work
directory holds third-party responses and is not part of the repository.
