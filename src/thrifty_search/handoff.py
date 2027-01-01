"""What a product_search refusal tells the caller's own web search.

A refusal carries `fallback`: why no price was named, what was tried and a
query to search for instead. Text only: nothing here makes a request. The
contract for callers is in docs/product-search.md.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any

NO_OFFERS = "no_offers"
NO_MATCH = "no_matching_listing"
NO_TRUSTED_SELLER = "no_trusted_seller"
VARIANT = "variant_not_confirmed"
CONDITION = "condition_not_as_asked"
OVER_CAP = "over_price_cap"
FEW_RATINGS = "too_few_ratings"
NEEDS_KEY = "ranking_needs_key"
UNCLEAR = "query_unclear"

# near misses that name the model but another, or no, version of it
VARIANT_REASONS = frozenset(
    {"variant_missing", "capacity_or_size_conflict", "platform_unconfirmed"}
)
# a product phrase of nothing else names no product ("cheapest one")
_EMPTY_WORDS = frozenset(
    "one ones it this that these those thing things item items product products "
    "something anything of for a an the".split()
)


def names_product(product: str) -> bool:
    """Whether a product phrase says anything that can be searched for."""
    return any(
        any(c.isalnum() for c in word) and word.lower().strip(".,!?") not in _EMPTY_WORDS
        for word in product.split()
    )


def price_query(
    product: str, *, any_condition: bool, seller: str | None, cap: float | None
) -> str:
    """A web search for one product's price, asking for a new unit by default."""
    words = [product]
    if not any_condition and product.lower().split()[-1:] != ["new"]:
        words.append("new")
    words.append("price")
    if seller:
        words.append(f"at {seller}")
    if cap:
        words.append(f"under ${cap:g}")
    return " ".join(words)


def tried(source: str, listings: int, rejected: Mapping[str, int]) -> str:
    """One line on what was looked at and the commonest reasons it fell short."""
    top = ", ".join(f"{n} {why}" for why, n in Counter(rejected).most_common(3))
    line = f"{source}: {listings} listing{'' if listings == 1 else 's'}"
    return f"{line} ({top})" if top else line


def build(reason: str, *, looked_at: str = "", query: str = "") -> dict[str, Any]:
    """The `fallback` field. Without a query there is nothing to search for."""
    out = {"reason": reason, "tried": looked_at, "query": query}
    return {k: v for k, v in out.items() if v}
