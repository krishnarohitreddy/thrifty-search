"""Seller tiers for Google Shopping offers, judged by the `source` name only.

Shopping links point at Google, not the store, so there is no domain to
check. Names are matched whole: "Walmart" is trusted, "Walmart - Acme"
and "Walmart Deals" are not.
"""

from __future__ import annotations

import re

TRUSTED = "trusted"
THIRD_PARTY = "third_party_on_marketplace"
MARKETPLACE = "marketplace"
UNKNOWN = "unknown_seller"


def seller_key(name: str) -> str:
    """Comparable form of a seller name."""
    name = re.sub(r"\.com\b", "", name.lower())
    return re.sub(r"[^a-z0-9]", "", name)


def same_store(a: str, b: str) -> bool:
    """Whether two names mean one store: "Home Depot" is "The Home Depot"."""
    return seller_key(a).removeprefix("the") == seller_key(b).removeprefix("the")


_TRUSTED_NAMES = frozenset(
    seller_key(name)
    for name in (
        # first-party US retailers
        "Amazon.com", "Amazon", "Walmart", "Target", "Best Buy", "Costco",
        "Sam's Club", "BJ's Wholesale Club", "The Home Depot", "Home Depot",
        "Lowe's", "Macy's", "Kohl's", "Nordstrom", "Staples", "Office Depot",
        "GameStop", "B&H Photo-Video-Audio", "B&H Photo", "B&H", "Adorama",
        "Crutchfield", "Micro Center", "Newegg", "Abt", "Abt Electronics",
        "P.C. Richard & Son", "Wayfair", "Sephora", "Ulta Beauty",
        "Dick's Sporting Goods", "REI", "Bed Bath & Beyond", "Williams Sonoma",
        "Sur La Table", "Crate & Barrel", "Barnes & Noble", "Chewy",
        "JCPenney", "QVC", "HSN", "Ace Hardware", "Cabela's", "Bass Pro Shops",
        "Golf Galaxy", "Academy Sports + Outdoors", "Books-A-Million", "Bookshop.org", "H-E-B",
        "Nebraska Furniture Mart", "NFM", "Electronic Express", "Beach Camera",
        "ListenUp", "World Wide Stereo", "Meijer", "CVS Pharmacy", "Walgreens",
        "Petco", "PetSmart", "Tractor Supply Co.", "Zappos", "DSW", "IKEA",
        "West Elm", "Pottery Barn", "Northern Tool", "Harbor Freight", "Michaels",
        # brand stores
        "Apple", "Samsung", "Sony", "Microsoft", "Google Store", "Nintendo",
        "Dell", "HP", "Lenovo", "LG", "Bose", "Sonos", "JBL", "Dyson",
        "SharkNinja", "Shark", "Ninja", "KitchenAid", "Breville", "Cuisinart",
        "Vitamix", "Instant Pot", "iRobot", "Roborock", "Anker", "Logitech",
        "Canon", "Nikon", "GoPro", "Garmin", "Fitbit", "LEGO", "Nike",
        "Adidas", "New Balance", "DeWalt", "Milwaukee Tool", "YETI", "Stanley",
        "Keychron", "Levoit", "Weber", "Therabody", "Waterpik", "Philips",
        "Keurig", "DJI", "Meta", "Roku", "TCL", "Hisense", "ASUS", "Acer",
        "Razer", "Corsair", "HOKA", "ASICS", "Brooks Running",
    )
)  # fmt: skip

_MARKETPLACE_NAMES = frozenset(
    seller_key(name)
    for name in (
        "eBay", "Etsy", "Temu", "AliExpress", "Alibaba.com", "DHgate", "Wish",
        "Mercari", "Poshmark", "OfferUp", "StockX", "GOAT", "Whatnot",
        "Back Market", "Reebelo", "Swappa", "Amazon Resale", "Facebook Marketplace",
    )
)  # fmt: skip


# Shops outside the US show up in US results: by country domain, or by name.
_FOREIGN_DOMAIN = re.compile(r"\.(au|uk|ca|nz|in|ie|de|fr|it|es|nl|jp|cn|hk|sg|ae|za|br|mx|dk|se)\b")
_FOREIGN_NAMES = frozenset(
    seller_key(name)
    for name in (
        "Popcultcha", "Desertcart", "Ubuy", "Fruugo", "Play-Asia", "McGrocer",
        "Littlewoods", "Very", "Argos", "Currys", "JB Hi-Fi", "Zavvi", "Smyths Toys",
    )
)  # fmt: skip


def is_foreign(source: str) -> bool:
    """Whether the seller looks like a shop outside the US."""
    head = re.split(r"\s+[-–—|]\s+", source.strip(), maxsplit=1)[0]
    return bool(_FOREIGN_DOMAIN.search(head.lower())) or seller_key(head) in _FOREIGN_NAMES


def seller_tier(source: str) -> str:
    """Classify a Serper `source` string into one of the tier constants."""
    # seller_key keeps ASCII only, so extra words in another script would vanish
    if any(c.isalpha() and not c.isascii() for c in source):
        return UNKNOWN
    parts = re.split(r"\s+[-–—|]\s+", source.strip(), maxsplit=1)
    head = seller_key(parts[0])
    if len(parts) > 1:
        known = head in _TRUSTED_NAMES or head in _MARKETPLACE_NAMES
        return THIRD_PARTY if known else UNKNOWN
    if head in _MARKETPLACE_NAMES:
        return MARKETPLACE
    return TRUSTED if head in _TRUSTED_NAMES else UNKNOWN
