# Limitations

- Free search scrapes Bing with a browser user agent. It can be blocked,
  throttled or broken by a page change. Check that your use fits each
  service's terms.
- `robots.txt` is checked by `read_page` and the fallback page reader, not by
  the normal search path's page fetching.
- Without a Serper key, price search often finds little and cannot rank.
- Routing and product matching are rule-based word lists. An unusual brand or
  phrasing can be read the wrong way.
- Product condition and variant are read from listing titles. Shipping, tax,
  stock and membership pricing are ignored.
- Ratings can be pooled across sizes or generations, and can be gamed.
- Page text and listing titles are untrusted third-party content and can carry
  prompt injection.
- The Tavily and Exa adapters are tested against documented response shapes,
  not the live services.
- The comparison below is not an accuracy guarantee. See
  [development.md](development.md) for what the evals can show.

## About the comparison numbers

The 77% without a key assumes Wikipedia is not limiting requests: the test
waited and asked again when it did, which normal use does not, so expect
less when many questions are asked in a row. On a small sample of harder
public questions (TriviaQA, NQ Open, SimpleQA, HotpotQA), about a third
were found without a key.

Measured on 2026-12-30 with easy factual questions that were not used for
tuning; harder or open-ended questions may do worse. "Answer found" means
the expected words appear in the returned text, which does not prove the
answer is right. "Regular search" is an approximation: one Google search
through Serper plus the text of the top 3 pages, not any particular
assistant's search. To rerun it, see `eval/run_accuracy_eval.py`.
