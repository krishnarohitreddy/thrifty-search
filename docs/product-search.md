# Product search

Prices are US dollars from US-oriented searches. With `SERPER_API_KEY` set,
`product_search` uses Google Shopping and fixed rules, with no LLM.

## Two modes

| Mode | Example queries | Answer |
|---|---|---|
| exact (a model code, or a brand with a model name) | `Sony WH-1000XM5`, `cheapest Nintendo Switch OLED`, `Ninja AF101 at Target` | one price from a trusted seller, up to 2 alternatives, or a refusal |
| recommend (a kind of product, including replacement parts) | `best earbuds under $50`, `air fryer for a family of 4` | up to 3 distinct models with a short reason each |

"under $300", "max $300" and "on Target" are honoured. Only a short list of
known misspellings is corrected. The product searched for is returned as
`product`.

## Exact mode

Brand, model, size and variant must match the title. Used items, accessories,
bundles, the wrong form factor, special editions and prices below 0.6 times the
typical price that no other seller comes near are rejected. Trusted sellers are
a fixed list of US retailers and brand stores in
[`price_sellers.py`](../src/thrifty_search/price_sellers.py).

A pick may carry a `caveat`: a format word missing from the title, a men's or
women's version, or a price far below the other listings.

## Recommend mode

Ranking uses Google Shopping star ratings weighted by review count, **not
testing**. Models rated under 3.8 or by fewer than 10 people are dropped, so
there may be fewer than 3 picks. Trusted sellers come first (others only to fill
the list, and labelled), brands are varied where possible, and accessories,
bundles, refurbished and marketplace listings are left out. "cheap" keeps to the
cheaper half.

## Refusals

A refusal is a normal result. It may list `near_misses` (a trusted listing that
does not confirm the model). A near miss is not an answer.

A request too vague to price, from a run with no API keys on 2026-12-30 —
`product_search("cheapest one")`:

```json
{"mode":"exact","product":"cheapest one","source":"bing","refusal":"REFUSAL: no offer passed the trust gate, so no best price is named.","note":"Sellers checked by link domain where possible. Check before buying."}
```

## Without Serper

If there is no key, or Serper cannot be asked (bad key, no credit, network), the
free path scrapes Bing Shopping and result pages. It checks the seller against
the link's destination domain where the link can be decoded, often finds little,
and cannot rank a kind of product because it has no ratings. After a Serper
failure the reply includes `serper_error`.

## What is not checked

- Serper sellers are **not verified**: links go to Google Shopping, so the only
  evidence is the seller name Google reports.
- Condition, bundle, edition and variant come from titles. A title that does not
  say "refurbished" is not caught.
- Shipping, tax, stock and membership pricing are ignored.
- Exact mode refuses listings that omit the model from the title.
- With only two offers far apart, the lower one may be flagged as an outlier.
- Results are cached for 15 minutes by default.
