"""Home page catalog for Valley Table.

summary() turns the loaded guide into the /api/guide payload: price band
counts, the guide median and one display record per location, sorted
best-first. Standard library only.
"""

from __future__ import annotations

import math
import re
import statistics
import unicodedata
from datetime import date

import hours

# Upper bounds of the first three bands. The fourth is $25 and over, the fifth no price.
BAND_LIMITS = (10, 15, 25)
NO_PRICE = len(BAND_LIMITS) + 1
ACTIVITIES = ("recent", "indirect", "unknown")
UNUSABLE = ("not listed", "unclear")

# Broad browsing facets matched against the folded cuisine. A place can sit in several.
FACETS = (
    ("Mexican", r"mexic|tex.?mex|taco|taquer|tortill|torta|gordita|elote|antojito|barbacoa|birria|botanero|poblano|veracruz|monterrey|pan dulce"),
    ("Seafood", r"seafood|cevich|fish|oyster"),
    ("Barbecue", r"barbecue|bbq"),
    ("American", r"\bamerican|burger|hot dog|diner|wings|steak|\bdeli\b|sandwich|bar food|country cooking"),
    ("Breakfast and brunch", r"breakfast|brunch"),
    ("Cafes and bakeries", r"\bcafe|coffee|bakery|pan dulce|pastr|espresso|boba"),
    ("Pizza and Italian", r"pizz|italian"),
    ("Asian", r"asian|chinese|japanese|korean|vietnam|\bthai\b|filipino|sushi|teppanyaki|hibachi|robata|nikkei|poke|hawaiian"),
    ("Middle Eastern and Mediterranean", r"mediterr|middle eastern|\barab|palestin|lebanese|persian"),
    ("Indian", r"indian|pakistan"),
    ("Latin American and Caribbean", r"latin|salvador|pupusa|argentin|peruv|jamaica|caribbean"),
    ("Vegan and healthy", r"vegan|plant-based|healthy|meal prep|salad"),
    ("Food trucks and stands", r"truck|\bstand\b|stall|food-court"),
    ("Bars and brewpubs", r"\bbar and|sports bar|brewpub|taproom|cantina|cocktail|tavern|bar food"),
)
FACET_RES = tuple((name, re.compile(pattern)) for name, pattern in FACETS)
OTHER = "Other"


def fold(value: object) -> str:
    """Lowercase and strip accents, as the server and the old page did."""
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def price(value: object) -> float | int | None:
    """A usable meal estimate, or None. Zero counts, bools and non-finite numbers do not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def band(value: object) -> int:
    """Band index from the unrounded price. 0 under $10, 1 $10 to under $15, 2 $15 to under $25, 3 $25 and over, 4 no price."""
    p = price(value)
    if p is None:
        return NO_PRICE
    for i, limit in enumerate(BAND_LIMITS):
        if p < limit:
            return i
    return len(BAND_LIMITS)


def facets(cuisine: object) -> list[str]:
    c = fold(cuisine).replace("latin american", "latinamerican")
    return [name for name, rx in FACET_RES if rx.search(c)] or [OTHER]


def record(r: dict, weekday: int) -> dict:
    """One location as the home page shows it, with its listed hours for that weekday."""
    activity = r.get("activity")
    return {
        "id": r["id"],
        "name": text(r.get("name")),
        "brand": text(r.get("brand")),
        "street": text(r.get("street")),
        "city": text(r.get("city")),
        "cuisine": text(r.get("cuisine")),
        "food": text(r.get("food")),
        "price": price(r.get("price")),
        "activity": activity if activity in ACTIVITIES else "unknown",
        "facets": facets(r.get("cuisine")),
        "listed": hours.week(text(r.get("hours")))[weekday],
    }


def summary(guide, today: date) -> dict:
    """The /api/guide payload for one local day. The server builds it once per day."""
    weekday = today.weekday()
    records = [record(r, weekday) for r in guide.ordered]
    # Places with a price, a dish and readable hours today come first. The sort is stable, so guide order breaks ties.
    records.sort(key=lambda it: not (it["price"] is not None and it["food"] and it["listed"] not in UNUSABLE))
    bands = [0] * (NO_PRICE + 1)
    for it in records:
        bands[band(it["price"])] += 1
    prices = [it["price"] for it in records if it["price"] is not None]
    return {
        "updated": guide.updated,
        "today": today.isoformat(),
        "limits": list(BAND_LIMITS),
        "bands": bands,
        "median": statistics.median(prices) if prices else None,
        "restaurants": records,
    }
