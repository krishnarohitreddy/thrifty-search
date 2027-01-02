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

A store named in the question ("at Target") leads, even when another is cheaper.
If none of its listings passes, the pick is from another store and the `caveat`
says so.

A pick may carry a `caveat`: the store asked for was not found, the title does
not state the size or capacity asked for, a format word is missing, a men's or
women's version, or a price far below the other listings. A title that states
the size is preferred to a cheaper one that does not. An alternative, or a pick in
recommend mode, that leaves it out is marked `unstated`.

With a key, a question that finds no usable price, or no listing from the store
named, gets one more Google Shopping search in other words: brand and model code,
the store's name, or "new" added. That costs 2 more credits and is not done when
only the price limit was in the way. `THRIFTY_SEARCH_PRODUCT_RETRY=0` turns it
off. What these rules do to the [benchmark](benchmarks.md) has not been measured.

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

Every refusal carries `fallback`, for the caller's own web search:

| Field | Meaning |
|---|---|
| `reason` | why no price was named (below) |
| `tried` | where it looked, how many listings it saw and the commonest reasons they were rejected; absent if nothing was searched |
| `query` | what to search for instead, keeping the seller and price limit asked for; absent if the question names no product |

| `reason` | No price because |
|---|---|
| `no_offers` | the source returned no listings |
| `no_matching_listing` | none of the listings was the product |
| `no_trusted_seller` | the product was listed, but by no seller on the trusted list (without Serper: none passed the trust gate) |
| `variant_not_confirmed` | trusted listings name the model but another size, capacity or platform, or do not say which |
| `condition_not_as_asked` | the matching listings are used or refurbished (or new, when a used one was asked for) |
| `over_price_cap` | matching listings cost more than the limit |
| `too_few_ratings` | recommend mode: too few or too low ratings to rank |
| `ranking_needs_key` | recommend mode without Serper |
| `query_unclear` | the question names no product, or is too long |

The tests' faked reply with one eBay listing gives:

```json
{"refusal":"REFUSAL: no listing matched the product from a trusted seller, so no best price is named.","fallback":{"reason":"no_trusted_seller","tried":"Google Shopping: 1 listing (1 marketplace)","query":"Sony WH-1000XM5 new price"}}
```

## Falling back to web search

`product_search` never runs the fallback search itself. An agent, or the host
it runs in, should:

1. Call `product_search` first. If it returns a `pick` or `picks`, use them.
2. On a `refusal`, search the web for `fallback.query`. Without a `query`, ask
   the user which product they mean.
3. Check the condition of what that search finds, in the listing's title and on
   its page (`read_page` can open it). Never give a used, refurbished, renewed
   or open-box price as the plain price: leave it out or label it. If the
   condition is not stated, say so.
4. Check that the size, capacity and model are the ones asked for, above all
   after `variant_not_confirmed`.
5. Say that the price came from a web search, not from `product_search`.

The tool description tells the model the essentials of this. The server cannot
enforce it: what the web search finds never passes through its checks. The
combined path **has not been benchmarked**; [benchmarks.md](benchmarks.md)
measures the tool and ordinary web search separately.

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
