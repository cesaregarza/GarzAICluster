#!/usr/bin/env python3
"""Valley Table web service.

Serves the guide, its data file, a stateless, read-only MCP endpoint
(streamable HTTP transport, JSON replies only) and the Explore dish search.
Standard library only.

Every served file comes from a fixed allowlist and is read once at startup,
as are the Explore index and keys. After that the process reads no files. Its
only outbound network use is Explore: a phrase a visitor submits from this
site is sent to OpenAI for an embedding, when a key and a valid index are
configured. The visitor can also allow TypeSafe to screen related dish
titles and methods against that phrase. Mood buttons, ordinary search,
place pages and MCP stay local.

The one exception is opt-in. With --hours-snapshot FILE the process looks at
that one operator-named file every few seconds and, when it holds a complete
guide that differs from the bundled data.json only in listed weekly hours and
the guide date, serves that guide instead. Anything else keeps the guide
already being served. See research/guide-store.md.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import stat
import sys
import threading
import time
import unicodedata
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import NamedTuple
from urllib.parse import parse_qs, quote, unquote, urlsplit

# The page modules sit beside this file. Python -I leaves the script directory off
# sys.path, so this explicitly trusts the reviewed directory containing server.py
# for its companion modules (catalog, hours, place). The operator's --root never
# adds an import path of its own, though it may be this same directory, as it is
# in the deployment.
SITE_DIR = os.path.dirname(os.path.abspath(__file__))
if SITE_DIR not in sys.path:
    sys.path.insert(0, SITE_DIR)

import catalog  # noqa: E402
import discovery  # noqa: E402
import foods  # noqa: E402
import hours  # noqa: E402
import place  # noqa: E402
import vocabulary  # noqa: E402

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
SERVER_VERSION = "1.0.0"

MAX_BODY = 64 * 1024
MAX_CONNECTIONS = 32
SOCKET_TIMEOUT = 15
MAX_LIMIT = 15
DEFAULT_LIMIT = 10
MAX_OFFSET = 100_000
MAX_TOKENS = 12
MAX_MATCHES = 3
MAX_QUERY = 200

# POST /api/explore takes exactly one of {"query": "1 to 120 characters"} or {"vibe": key}.
# A query may add either "local": true to stay local or "typesafe": true to opt into Jev.
EXPLORE_BODY = 2048
MAX_EXPLORE = 120
EXPLORE_LIMIT = 12
VIBES = tuple(discovery.VIBES)
EXPLORE_STATUS = ("ok", "local", "unavailable", "limited")
# Control characters, lone surrogates and line or paragraph separators are refused.
UNPRINTABLE = frozenset({"Cc", "Cs", "Zl", "Zp"})

# Optional "menus" groups on a record. Anything outside these values reads as unknown.
METHODS = tuple(vocabulary.VOCABULARY.methods)
CHANNELS = ("restaurant", "pickup", "delivery", "listing")
DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ---- dish search vocabulary ---------------------------------------------------
# The vocabulary file explains each of these. A method word or phrase asks for menu
# items whose source states that method, and a food word from CONCEPTS names the
# main food of the same dish.
VOCAB = vocabulary.VOCABULARY
METHOD_WORDS = VOCAB.methods
METHOD_PHRASES = tuple(
    sorted(
        ((tuple(p.split()), m) for m, phrases in METHOD_WORDS.items() for p in phrases),
        key=lambda pm: -len(pm[0]),
    )
)
CONCEPTS = VOCAB.concepts
SYNONYMS = {w: c for c, words in CONCEPTS.items() for w in words}
# Other dishes already named by the selector or Explore can coincide with a
# partial restaurant name ("ramen" in "Ramen Bar"). Such a name may still be
# found in ordinary search, but it cannot establish that the dish is on a menu.
DISH_NAMES = {discovery.stem(term) for kind in foods.KINDS.values() for term in kind.search}
DISH_NAMES.update(discovery.stem(term) for family in discovery.FOODS.values() for term in family)
NARROWER = VOCAB.narrower
IMPLIED_BY = VOCAB.implied_by
MEATLESS = VOCAB.meatless
MODIFIERS = VOCAB.modifiers
NO_FLAVOR = VOCAB.no_flavor
STOPWORDS = frozenset("a an the of with and or w in on for de del la las el los con y en al o".split())
LOCATION_JOINERS = frozenset(("in", "on", "en"))
# Shorten address words only in the street field or next to a street name in a query.
# In particular, the W of a street must survive even though "w" can mean "with".
DIRECTIONS = {"north": "n", "south": "s", "east": "e", "west": "w"}
SUFFIXES = {
    "street": "st", "road": "rd", "avenue": "ave", "boulevard": "blvd", "drive": "dr",
    "lane": "ln", "highway": "hwy", "expressway": "expy", "parkway": "pkwy", "court": "ct",
}
STREET_WORDS = DIRECTIONS | SUFFIXES
# A parenthesis that starts with a count, such as "(6 wings)" or "(1/2 lb)", is part of the dish.
COUNT_PAREN = re.compile(r"[(\[]\s*(\d[^)\]]*)[)\]]")
# The head of a dish is its main food, the text before the first side, add-on or
# second dish. A slash splits two dishes ("Fish / Wings Combo") but not a fraction ("1/2").
HEAD_SPLIT = re.compile(
    r"[,;:(\[|&+]|\bw/|(?<!\d)/|/(?!\d)|\s-\s"
    r"|\b(?:with|and|or|plus|over|on|atop|served|side|sides|includes|y|con|o|sobre)\b"
)
# Two method words joined by "and", "&", "/" and the like ("Smoked & Fried Wings")
# describe one dish, so they join before the head is cut. Only a method word right
# beside another counts, so "Fried Chicken and Grilled Wings" still splits.
METHOD_TOKENS = frozenset(p for ps in METHOD_WORDS.values() for p in ps if " " not in p)
_METHOD_ALT = "|".join(sorted(METHOD_TOKENS, key=len, reverse=True))
METHOD_PAIR = re.compile(
    r"\b(%s)\s*(?:&|\+|/|\b(?:and|or|y|o)\b)\s*(?=(?:(?:deep|pan)[\s-]+)?(?:%s)\b)" % (_METHOD_ALT, _METHOD_ALT)
)
# A dish name ending in one parenthesis of only food and method words, such as
# "Teba Yaki (chicken wings)", gives its main food in other words.
ALT_NAME = re.compile(r"^([^()\[\]]*)\(([^()\[\]]*)\)\s*$")
# Words that mark a combo or plate, whose parenthesis may list its parts.
COMBO_WORDS = frozenset("combo combos meal meals plate plates platter platters".split())
SEGMENT_SPLIT = re.compile(r"[,.;:!?()\[\]/|&+]|\b(?:and|with|or|plus|y|con|o)\b")

# URL path -> (file in the site directory, content type). Nothing else is read.
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/list.js": ("list.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/base.css": ("base.css", "text/css; charset=utf-8"),
    "/place.css": ("place.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/geist.woff2": ("geist.woff2", "font/woff2"),
    "/geist-mono.woff2": ("geist-mono.woff2", "font/woff2"),
    "/api/restaurants": ("data.json", "application/json; charset=utf-8"),
}
# Every script and style above is also served at /assets/<digest>/<name>, a URL that changes
# with its bytes, and page heads point there. The plain paths stay for old pages.
PINNED = tuple(p for p in ASSETS if p.endswith((".js", ".css")))
PINNED_REF = re.compile(r'\b(src|href)="([^"]*)"')
IMMUTABLE = "public, max-age=31536000, immutable"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Strict-Transport-Security": "max-age=31536000",
}

POST_ONLY = ("/mcp", "/api/explore")

# ---- hours snapshot -----------------------------------------------------------
# The file --hours-snapshot names is one JSON header line, then the exact guide bytes:
#   {"kind":"valley-table.guide-snapshot.v1","revision":"<sha256 of the guide bytes>","size":<their length>}
MAX_GUIDE = 620_000  # bytes of guide a snapshot may hold, the same cap the menu importer keeps
SNAPSHOT_KIND = "valley-table.guide-snapshot.v1"
SNAPSHOT_HEADER = 256
# The one earlier bundled guide whose snapshots are still taken after branches were added
# behind its own: how many branches it had, and the sha256 of _exact() of all of it.
ORIGINAL_BRANCHES = 546
ORIGINAL_GUIDE = "6af94be67c5bd67e7fce3ed95293e7daeb707f55f896f19a3fe344110645c7b3"
REFRESH_SECONDS = 5  # the least time between two looks at the snapshot file
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

ACTIVITY_RANK ={"recent": 0, "indirect": 1, "unknown": 2}

NOTES = (
    "Baton coordinates research agents that check restaurant sites, menus and dated "
    "reports online. The price field estimates one meal per person before tax, tips "
    "and fees. Sample prices in menu (dishes in search results) are single items kept "
    "separate from that estimate. The priceBasis field names where the estimate comes "
    "from. A basis of delivery means delivery app prices, which often run higher. A "
    "basis of local means typical prices at comparable places nearby. An activity of "
    "recent means dated evidence of service, including drinks, takeaway or delivery, "
    "in the 90 days before checked. An activity of indirect means menus, listings or "
    "dated reports that suggest operation without showing service in that window. An "
    "activity of unknown means no recent evidence either way. The serviceDate field is "
    "the date on the report or page, which can be its publication date, and is null "
    "when no exact day is known, for example month-only evidence. Hours come from "
    "sources and may be out of date. The guide makes no claim about in-person visits, "
    "being open now or a particular kitchen service. The menus field holds checked "
    "menu items grouped by source, each group with its source link, the day it was "
    "checked and a channel of restaurant, pickup, delivery or listing. A group shows "
    "what that source listed and may be partial. Item prices there are single items "
    "and are null when the source gives none. An item methods list holds every "
    "cooking method its source states, for example smoked and fried, and is empty "
    "when unknown. A dish name alone never sets a method. A query with method words "
    "such as fried, grilled, fritas or a la parrilla matches only items whose stated "
    "methods include all of them, and its food words must name the main food of that "
    "dish, not a side. Without a method, food words must still share one dish or one "
    "phrase of the description. The matches field shows up to three matching items "
    "with price, methods, channel, source and checked date, and matchCount gives how "
    "many items matched. A match with kind sample comes from the older sample prices "
    "in menu and has no methods. An atmosphere field, present only when valid, holds "
    "one short paraphrase of what diners report about this address, the day it was "
    "checked and one or two source links. It is reported experience with no guarantee. "
    "Its words can find the place in search and never count as menu matches."
)

TOOLS = [
    {
        "name": "search_restaurants",
        "title": "Search restaurants",
        "description": (
            "Search the Valley Table guide to restaurants in McAllen and the Texas "
            "Rio Grande Valley. Words match names, dishes, cuisines, streets, cities "
            "and descriptions, in English or Spanish. Food words must share one dish or "
            "one phrase. A cooking method such as fried, grilled, alitas fritas or a la "
            "parrilla matches menu items whose source states that method for the main "
            "food of the dish. Each result lists up to three matching menu items with "
            "item price, methods, channel, source and date. Results are "
            "ordered with recent dated evidence of service and sample menu prices first, "
            "and each result links to its sources."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "maxLength": MAX_QUERY,
                    "description": (
                        "Words to match, for example 'fried wings', 'alitas a la parrilla', "
                        "'tacos de trompo' or 'pho'."
                    ),
                },
                "city": {
                    "type": "string",
                    "maxLength": 80,
                    "description": "Exact city name, for example McAllen, Edinburg, Mission or Pharr.",
                },
                "max_price": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Highest per-person meal estimate in US dollars. Places without an estimate are excluded.",
                },
                "recent_only": {
                    "type": "boolean",
                    "description": "Only places with dated evidence of service in the 90 days before their check.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIMIT,
                    "default": DEFAULT_LIMIT,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Search restaurants",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "get_restaurant",
        "title": "Get restaurant",
        "description": (
            "Get one Valley Table entry by id, with address, hours as listed, meal "
            "estimate and basis, sample menu prices, checked menu items grouped by source "
            "with channel, date, item price and stated cooking methods, evidence date and "
            "source links."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "maxLength": 200, "description": "Restaurant id from search_restaurants."}
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Get restaurant",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]

INSTRUCTIONS = (
    "Read-only guide to restaurants in McAllen and the Rio Grande Valley of Texas, "
    "powered by Baton. Use search_restaurants to find places and get_restaurant for "
    "full details. Cite the source links. " + NOTES
)


def fold(value: object) -> str:
    """Lowercase and strip accents so 'Jalapeño' matches 'jalapeno'."""
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def https_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 2048:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.netloc)


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text)


def item_price(value: object) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def clean_menus(r: dict) -> list[dict]:
    """The record's menus groups with every field checked. Groups without an https source are dropped."""
    groups = r.get("menus")
    out = []
    for g in groups if isinstance(groups, list) else []:
        if not isinstance(g, dict) or not https_url(g.get("source")):
            continue
        items = []
        for it in g.get("items") if isinstance(g.get("items"), list) else []:
            dish = it.get("dish") if isinstance(it, dict) else None
            if not isinstance(dish, str) or not dish.strip():
                continue
            raw = it.get("methods")
            methods = []
            for m in raw if isinstance(raw, list) else []:
                if isinstance(m, str) and m in METHODS and m not in methods:
                    methods.append(m)
            items.append({"dish": dish.strip(), "price": item_price(it.get("price")), "methods": methods})
        checked = g.get("checked")
        channel = g.get("channel")
        out.append({
            "source": g["source"],
            "checked": checked if isinstance(checked, str) and DAY.match(checked) else None,
            "channel": channel if channel in CHANNELS else None,
            "items": items,
        })
    return out


def concept_at(concept: str, toks: list[str]) -> bool:
    """True when the words name this food, skipping flavor uses such as 'wing sauce'."""
    syn = CONCEPTS[concept]
    for i, t in enumerate(toks):
        if t in syn and (i + 1 == len(toks) or toks[i + 1] not in MODIFIERS or concept in NO_FLAVOR):
            return True
    if any(concept_at(c, toks) for c in NARROWER.get(concept, ())):
        return True
    return any(
        concept_at(src, toks) and not MEATLESS.intersection(toks) for src in IMPLIED_BY.get(concept, ())
    )


def dish_head(text: str) -> list[str]:
    """Words of a folded dish name's main food, before any side, add-on or second dish."""
    text = METHOD_PAIR.sub(r"\1 ", COUNT_PAREN.sub(r" \1 ", text))
    alt = ALT_NAME.match(text)
    if alt:
        # A name with no known food word, followed by a plain parenthesis with no side,
        # add-on or combo word, gives its main food there: "Teba Yaki (chicken wings)".
        name, other = words(alt.group(1)), words(alt.group(2))
        if (name and any(w in SYNONYMS for w in other) and not HEAD_SPLIT.search(alt.group(1))
                and not HEAD_SPLIT.search(alt.group(2)) and not any(w in SYNONYMS for w in name)
                and not COMBO_WORDS.intersection(name)
                and all(w in SYNONYMS or w in METHOD_TOKENS or w in STOPWORDS for w in other)):
            return name + other
    return words(HEAD_SPLIT.split(text, 1)[0])


def has_word(toks: list[str], word: str) -> bool:
    return any(t.startswith(word) for t in toks)


def has_run(hay: list[str], needle: list[str]) -> bool:
    n = len(needle)
    return n > 0 and any(hay[i : i + n] == needle for i in range(len(hay) - n + 1))


def street_parts(toks: list[str]) -> list[str]:
    return [STREET_WORDS.get(t, t) for t in toks]


class Query:
    """A search string split into stated cooking methods, food concepts and other words."""

    def __init__(self, text: str, limit: int | None = MAX_TOKENS, *, cities=(), street_names=()):
        # Ordinary search and MCP keep the first MAX_TOKENS words. Explore, whose
        # phrase the server already bounds, passes limit=None to read all of it.
        raw = words(fold(text))
        self.name_key = "".join(raw)
        toks = raw[:limit]
        # A state suffix belongs to a known city only. Texas is also a word in
        # restaurant names, street names and dishes.
        end = toks[:-1] if toks and toks[-1] in ("tx", "texas") else toks
        self.city = next((c for c in cities if end[-len(c):] == c), None)
        name = []
        explicit_city = False
        if self.city:
            toks = end
            name = toks[:-len(self.city)]
            if name and name[-1] in LOCATION_JOINERS:
                explicit_city = name[-1] in ("in", "en")
                name = name[:-1]
        # Require adjacent address words, so Suite N cannot satisfy N Main St.
        # Only rewrite those positions, preserving "street tacos on Main Street"
        # and leaving the city ("South Padre Island") out of street parsing.
        parts = street_parts(toks[:-len(self.city)] if self.city else toks)
        self.street = set()
        for i, (a, b) in enumerate(zip(parts, parts[1:])):
            if ((a in DIRECTIONS.values() and b in street_names)
                    or (a in street_names and b in SUFFIXES.values())
                    or (a in ("expy", "hwy") and b.isdigit())):
                self.street.add((a, b))
                toks[i:i + 2] = a, b
        self.tokens = toks
        self.methods: set[str] = set()
        self.concepts: list[str] = []
        self.words: list[str] = []
        distinctive_name = False
        i = 0
        while i < len(toks):
            for phrase, method in METHOD_PHRASES:
                if tuple(toks[i : i + len(phrase)]) == phrase:
                    self.methods.add(method)
                    i += len(phrase)
                    break
            else:
                t = toks[i]
                i += 1
                concept = SYNONYMS.get(t)
                if concept:
                    if concept not in self.concepts:
                        self.concepts.append(concept)
                elif t not in STOPWORDS and t not in self.words:
                    self.words.append(t)
                    if i <= len(name):
                        distinctive_name = True
        # Only words before the city and outside food or method phrases can
        # identify a business. A method-bearing name needs an explicit in/en.
        self.local_name_key = "".join(name) if distinctive_name and (not self.methods or explicit_city) else ""
        self.empty = not (self.methods or self.concepts or self.words)

    def covers(self, toks: list[str], dish_words: list[str]) -> bool:
        """Every food concept and dish word sits in these words."""
        return all(concept_at(c, toks) for c in self.concepts) and all(has_word(toks, w) for w in dish_words)

    def dish_hit(self, item: dict, dish_words: list[str]) -> bool:
        if self.methods:
            # Every requested method is stated for the item, and the food is its main food,
            # or the query is the item's entire title, word for word and in order.
            return self.methods <= set(item["methods"]) and (
                self.covers(item["head"], dish_words) or self.tokens == item["toks"])
        return self.covers(item["toks"], dish_words)


class ToolError(Exception):
    """Invalid tool input, reported to the client as isError."""


class Match(NamedTuple):
    """Place and exact-name evidence are independent of menu evidence."""
    matched: bool
    items: list[dict]
    place: bool = False
    exact: bool = False


class Asset:
    def __init__(self, body: bytes, content_type: str):
        self.body = body
        packed = gzip.compress(body, mtime=0)
        # Already-compressed files such as fonts go out as they are.
        self.gzipped = packed if len(packed) < len(body) else None
        self.content_type = content_type
        self.etag = '"%s"' % hashlib.sha256(body).hexdigest()[:32]


class Guide:
    """Loaded data plus the read-only search used by MCP."""

    query_type = Query  # for callers that parse phrases as find() does without importing this module

    def __init__(self, data: dict, public_url: str):
        restaurants = data.get("restaurants") if isinstance(data, dict) else None
        if not isinstance(restaurants, list):
            raise ValueError("data.json needs a restaurants list")
        self.public_url = public_url.rstrip("/")
        updated = data.get("updated")
        self.updated = updated if isinstance(updated, str) and DAY.match(updated) else None
        self.by_id: dict[str, dict] = {}
        for r in restaurants:
            rid = r.get("id") if isinstance(r, dict) else None
            if not isinstance(rid, str) or not rid or rid in self.by_id:
                raise ValueError("every restaurant needs a unique non-empty string id")
            self.by_id[rid] = r

        ordered = sorted(restaurants, key=lambda r: fold(r.get("name")))
        ordered.sort(key=lambda r: str(r.get("serviceDate") or ""), reverse=True)
        ordered.sort(
            key=lambda r: (
                ACTIVITY_RANK.get(r.get("activity"), 3),
                0 if r.get("menu") else 1,
                0 if fold(r.get("city")) == "mcallen" else 1,
            )
        )
        self.ordered = ordered
        self.index = {r["id"]: self._index(r) for r in ordered}
        self.cities = sorted({str(r.get("city") or "") for r in ordered} - {""})
        self.city_names = sorted([words(fold(c)) for c in self.cities], key=len, reverse=True)
        self.street_names = {w for ix in self.index.values() for pair in ix["street"] for w in pair}
        self.street_names.difference_update(DIRECTIONS.values(), STOPWORDS)

    @staticmethod
    def _index(r: dict) -> dict:
        """Precomputed search fields for one record."""
        menus = clean_menus(r)
        items = []
        seen = set()
        for g in menus:
            # Rows on the place page carry an anchor. A source the page refuses has no row there.
            shown = place.safe_url(g["source"]) is not None
            for it in g["items"]:
                text = fold(it["dish"])
                seen.add(" ".join(words(text)))
                anchor = place.item_anchor(g["source"], g["channel"], it["dish"]) if shown else None
                items.append({**it, "channel": g["channel"], "source": g["source"], "checked": g["checked"],
                              "kind": "menu", "anchor": anchor, "text": text})
        for m in r.get("menu") or []:
            dish = m.get("dish") if isinstance(m, dict) else None
            if not isinstance(dish, str) or not dish.strip():
                continue
            text = fold(dish)
            if " ".join(words(text)) in seen:
                continue  # the same dish is already in a checked menu group
            items.append({"dish": dish.strip(), "price": item_price(m.get("price")), "methods": [],
                          "channel": None, "source": None, "checked": None, "kind": "sample",
                          "anchor": None, "text": text})
        for it in items:
            it["toks"] = words(it["text"])
            it["head"] = dish_head(it.pop("text"))

        name = fold(r.get("name")).strip()

        def phrases(key: str) -> list[list[str]]:
            text = fold(r.get(key))
            if len(name) >= 3:
                text = text.replace(name, " | ")  # a place name never counts as a dish
            return [s for s in (words(part) for part in SEGMENT_SPLIT.split(text)) if s]

        dish_line = phrases("food")
        where = [fold(r.get(k)) for k in ("name", "brand", "street", "city")]
        names = [words(n) for n in where[:2] if n]
        street, city = street_parts(words(where[2])), words(where[3])
        where[2] = " ".join(street)
        loc = set(street + city)
        # Words of a valid atmosphere note, kept apart from dishes and description phrases.
        atmosphere = place.atmosphere(r)
        return {
            "note": frozenset(words(fold(atmosphere["note"]))) if atmosphere else frozenset(),
            "items": items,
            "menu_items": sum(len(g["items"]) for g in menus),
            "menu_count": sum(1 for it in items if it["anchor"]),
            "names": names,
            "name_keys": {"".join(n) for n in names if n},
            "street": set(zip(street, street[1:])),
            "city": city,
            "place": "\n".join(where),
            "place_words": loc.union(*names),
            "loc": loc,
            "segments": phrases("cuisine") + phrases("description") + dish_line,
            "dish_line": dish_line,
        }

    def match(self, rid: str, q: Query) -> tuple[bool, list[dict]]:
        """Whether a record matches, with the menu items that show why."""
        result = self._match(rid, q)
        return result.matched, result.items

    def _match(self, rid: str, q: Query) -> Match:
        """Whether a record matches, distinguishing a place from a matching dish."""
        ix = self.index[rid]
        # Food and method words alone still require dish evidence, even at a
        # restaurant named "Fried Wings". A name match never invents a menu hit.
        exact = bool(q.words) and q.name_key in ix["name_keys"]
        if not exact:
            if q.city and q.city != ix["city"]:
                return Match(False, [])
            # A full name before the city can itself contain a street or method.
            if q.local_name_key in ix["name_keys"]:
                return Match(True, [], place=True)
            if not q.street <= ix["street"]:
                return Match(False, [])
        if q.empty:
            return Match(True, [])
        if q.methods:
            # Only words naming the street or city may sit outside the dish. A name
            # never stands in for a stated method, but the exact full name, with at
            # least one word that is neither food nor method, still finds the place.
            dish = [w for w in q.words if w not in ix["loc"]]
            hits = [it for it in ix["items"] if q.dish_hit(it, dish)]
            return Match(bool(hits) or exact, hits, place=exact, exact=exact)
        if exact:
            return Match(True, [], place=True, exact=True)
        # "Taco Palenque in Mission" names a place. "Tacos in Mission" still
        # needs tacos, even at a restaurant with tacos in its name.
        if q.concepts and q.words:
            name = [w for w in q.tokens if w not in ix["loc"] and w not in LOCATION_JOINERS]
            if any(w in q.words for w in name) and any(has_run(n, name) for n in ix["names"]):
                return Match(True, [], place=True)
        # Words found in the name, street or city narrow the place. Every other word
        # and every food word must share one dish or one phrase of the description.
        dish = [w for w in q.words if w not in ix["place"]]
        if not (q.concepts or dish):
            terms = [w for w in q.words if w not in ix["loc"]] or [w for w in q.words if w not in ix["city"]]
            if discovery.stem(" ".join(terms)) in DISH_NAMES:
                return Match(True, [it for it in ix["items"] if q.dish_hit(it, terms)])
            # A substring can still suggest a place in ordinary search. To use
            # any item there as checked, account for every word of the location.
            whole = all(w in ix["place_words"] or w in LOCATION_JOINERS for w in q.tokens)
            return Match(True, [], place=whole)
        hits = [it for it in ix["items"] if q.dish_hit(it, dish)]
        ok = bool(hits) or any(q.covers(seg, dish) for seg in ix["segments"])
        # A query with no food word also finds the place when every other word is a
        # whole word of its atmosphere note. Only whole words of the name, street or
        # city are set aside here. The note never adds a menu hit.
        rest = [w for w in q.words if w not in ix["place_words"]]
        by_note = not q.concepts and bool(rest) and all(w in ix["note"] for w in rest)
        return Match(ok or by_note, hits)

    def _results(self, query: str, keep=None, limit: int | None = MAX_TOKENS):
        q = Query(query, limit, cities=self.city_names, street_names=self.street_names)
        for r in self.ordered:
            if keep is not None and not keep(r):
                continue
            result = self._match(r["id"], q)
            if result.matched:
                yield r, result

    def find(self, query: str, keep=None, *, limit: int | None = MAX_TOKENS) -> list[tuple[dict, list[dict]]]:
        return [(r, result.items) for r, result in self._results(query, keep, limit)]

    def serving(self, phrase: str) -> dict[str, dict | None]:
        """Ids whose menu items, dish line, cuisine line or description name this food, each with its proof.

        The same word rules as match(), without its other routes: a word in the
        name, street, city or atmosphere note never counts, so a taphouse is not
        a pho restaurant. A stated cooking method needs a menu item, as in match().

        The proof is what a reader can be shown as the reason: the first matching
        item with a row on the place page, else the first matching earlier sample,
        else the dish line when it names the food. It is None when only the cuisine
        line, the description or an item the place page leaves out names it.
        """
        q = Query(phrase)
        out: dict[str, dict | None] = {}
        for rid, ix in self.index.items():
            hits = [it for it in ix["items"] if q.dish_hit(it, q.words)]
            item = next((it for it in hits if it["anchor"]), None) or next((it for it in hits if it["kind"] == "sample"), None)
            if item:
                out[rid] = self.proof(item)
            elif not q.methods and any(q.covers(seg, q.words) for seg in ix["dish_line"]):
                out[rid] = {"from": "note"}
            elif hits or (not q.methods and any(q.covers(seg, q.words) for seg in ix["segments"])):
                out[rid] = None
        return out

    @staticmethod
    def proof(it: dict) -> dict:
        """One menu item as the reason a place serves a food. A checked item links to its row on the place page."""
        out = {"from": it["kind"], "dish": it["dish"], "price": it["price"]}
        if it["anchor"]:
            out["anchor"] = it["anchor"]
        return out

    @staticmethod
    def public_match(it: dict) -> dict:
        return {k: it[k] for k in ("dish", "price", "methods", "channel", "source", "checked", "kind")}

    @staticmethod
    def web_match(it: dict) -> dict:
        """A match for the page. A checked item also links to its row on the place page."""
        out = Guide.public_match(it)
        if it["anchor"]:
            out["anchor"] = it["anchor"]
        return out

    def query_matches(self, query: str) -> dict:
        """Ids matching a query, in guide order, with a few matching items each. Used by the page."""
        found = {r["id"]: result for r, result in self._results(query)}
        return {
            "query": query,
            "total": len(found),
            "ids": list(found),
            "places": [rid for rid, result in found.items() if result.place],
            "exact": [rid for rid, result in found.items() if result.exact],
            "matches": {
                rid: {"count": len(result.items), "items": [self.web_match(h) for h in result.items[:MAX_MATCHES]]}
                for rid, result in found.items()
                if result.items
            },
        }

    def page_url(self, rid: str) -> str:
        return "%s/place/%s" % (self.public_url, quote(rid, safe=""))

    @staticmethod
    def sources(r: dict, limit: int | None = None) -> list[dict]:
        out = [
            {"label": str(s.get("label") or ""), "url": s["url"]}
            for s in r.get("sources") or []
            if isinstance(s, dict) and https_url(s.get("url"))
        ]
        return out[:limit] if limit else out

    def summary(self, r: dict, hits: list[dict] = ()) -> dict:
        menu = [m for m in r.get("menu") or [] if isinstance(m, dict)]
        food = str(r.get("food") or "")
        return {
            "id": r["id"],
            "name": r.get("name"),
            "street": r.get("street"),
            "city": r.get("city"),
            "cuisine": r.get("cuisine"),
            "price": r.get("price"),
            "priceBasis": r.get("priceBasis"),
            "activity": r.get("activity"),
            "serviceDate": r.get("serviceDate"),
            "checked": r.get("checked"),
            "food": food if len(food) <= 240 else food[:237].rstrip() + "...",
            "dishes": [{"dish": m.get("dish"), "price": m.get("price")} for m in menu[:3]],
            "menuItems": self.index[r["id"]]["menu_items"],
            "matches": [self.public_match(h) for h in hits[:MAX_MATCHES]],
            "matchCount": len(hits),
            "page": self.page_url(r["id"]),
            "sources": self.sources(r, 3),
        }

    def search(self, args: dict) -> dict:
        query = _str_arg(args, "query", MAX_QUERY)
        city = _str_arg(args, "city", 80)
        recent_only = args.get("recent_only", False)
        if not isinstance(recent_only, bool):
            raise ToolError("recent_only must be true or false")
        max_price = args.get("max_price")
        if max_price is not None and (
            isinstance(max_price, bool)
            or not isinstance(max_price, (int, float))
            or not math.isfinite(max_price)
            or max_price < 0
        ):
            raise ToolError("max_price must be a non-negative number")
        limit = min(_int_arg(args, "limit", DEFAULT_LIMIT, 1), MAX_LIMIT)
        offset = _int_arg(args, "offset", 0, 0)
        if offset > MAX_OFFSET:
            raise ToolError("offset is too large")

        city_key = fold(city)

        def keep(r: dict) -> bool:
            if city_key and fold(r.get("city")) != city_key:
                return False
            if recent_only and r.get("activity") != "recent":
                return False
            if max_price is not None:
                price = r.get("price")
                if isinstance(price, bool) or not isinstance(price, (int, float)) or price > max_price:
                    return False
            return True

        matches = self.find(query, keep)
        page = matches[offset : offset + limit]
        result = {
            "total": len(matches),
            "offset": offset,
            "limit": limit,
            "next_offset": offset + limit if offset + limit < len(matches) else None,
            "results": [self.summary(r, hits) for r, hits in page],
            "notes": NOTES,
        }
        if city_key and city_key not in {fold(c) for c in self.cities}:
            result["known_cities"] = self.cities
        return result

    def get(self, args: dict) -> dict:
        rid = args.get("id")
        if not isinstance(rid, str) or not rid or len(rid) > 200:
            raise ToolError("id must be a non-empty string")
        r = self.by_id.get(rid)
        if r is None:
            raise ToolError("No restaurant has id %r. Use search_restaurants to find ids." % rid)
        record = dict(r)
        record["sources"] = self.sources(r)
        record.pop("atmosphere", None)
        atmosphere = place.atmosphere(r)
        if atmosphere:
            record["atmosphere"] = atmosphere
        if "menus" in r:
            record["menus"] = clean_menus(r)
        return {"restaurant": record, "page": self.page_url(rid), "notes": NOTES}


def _str_arg(args: dict, key: str, max_len: int) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_len:
        raise ToolError("%s must be a string of at most %d characters" % (key, max_len))
    return value.strip()


def _int_arg(args: dict, key: str, default: int, minimum: int) -> int:
    value = args.get(key, default)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ToolError("%s must be an integer of at least %d" % (key, minimum))
    return value


def _unique_keys(pairs: list) -> dict:
    if len({k for k, _ in pairs}) != len(pairs):
        raise ValueError("duplicate key")
    return dict(pairs)


def _no_constant(name: str):
    raise ValueError("non-finite number")


def strict_json(raw: bytes):
    """UTF-8 JSON with no duplicate key and no non-finite number. Raises ValueError."""
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("nested too deeply") from None


def weekly_hours(text: object) -> bool:
    """True for regular weekly hours in their one canonical spelling.

    Every day is listed as time ranges or Closed, at least one day is open, and the
    text is exactly what the hours reader would write back: runs of days with the
    same listing, Monday first, such as
    "Mon–Thu 11 am–10 pm · Fri–Sat 11 am–11 pm · Sun 11 am–10 pm".
    """
    if not isinstance(text, str):
        return False
    week = hours.week(text)
    if hours.UNCLEAR in week or hours.NOT_LISTED in week or hours.ALL_DAY in week or set(week) == {hours.CLOSED}:
        return False
    runs: list[list[str]] = []
    for day, listed in zip(WEEKDAYS, week):
        if runs and runs[-1][2] == listed:
            runs[-1][1] = day
        else:
            runs.append([day, day, listed])
    return text == " · ".join("%s %s" % (a if a == b else a + "–" + b, listed) for a, b, listed in runs)


def _exact(value: object) -> str:
    """A value as text that keeps key order and tells 1 from 1.0 from true."""
    return json.dumps(value, ensure_ascii=False)


def hours_changes(base: object, new: object) -> list[str]:
    """Ids of the branches whose hours differ between two parsed guides.

    Raises ValueError unless that is the whole difference: the same fields and
    branches in the same order, every value outside "hours" and "updated" exactly
    equal, each changed hours text passing weekly_hours(), and a changed guide
    date a real day that does not move back. Messages never quote guide text.
    """
    if not isinstance(base, dict) or not isinstance(new, dict) or list(base) != list(new):
        raise ValueError("guide fields differ")
    old, now = base.get("restaurants"), new.get("restaurants")
    if not isinstance(old, list) or not isinstance(now, list) or len(old) != len(now):
        raise ValueError("branch list differs")
    if _exact({**base, "updated": None, "restaurants": None}) != _exact({**new, "updated": None, "restaurants": None}):
        raise ValueError("guide differs outside hours")
    was, day = base.get("updated"), new.get("updated")
    if _exact(was) != _exact(day):
        if not isinstance(day, str) or not DAY.match(day):
            raise ValueError("guide date is not a day")
        date.fromisoformat(day)
        if isinstance(was, str) and DAY.match(was) and day < was:
            raise ValueError("guide date moves back")
    changed = []
    for a, b in zip(old, now):
        if (not isinstance(a, dict) or not isinstance(b, dict) or list(a) != list(b)
                or _exact({**a, "hours": None}) != _exact({**b, "hours": None})):
            raise ValueError("a branch differs outside its hours")
        if _exact(a.get("hours")) != _exact(b.get("hours")):
            if not weekly_hours(b.get("hours")):
                raise ValueError("changed hours are not regular weekly hours")
            changed.append(b.get("id"))
    return changed


def _hours_of(data: dict) -> list:
    """Every branch's hours value in guide order, for comparing two guides with the same branches."""
    return [r.get("hours") for r in data["restaurants"]]


def completed(bundled: dict, data: object) -> object:
    """A parsed snapshot of the pinned original guide with the bundle's added branches put behind it.

    Only a snapshot of exactly the original length is completed, and only when the bundle
    is the pinned original guide plus more branches at the end. Anything else is returned
    as it came. Nothing is vouched for here: hours_changes() still checks the whole result.
    """
    rows = bundled["restaurants"]
    now = data.get("restaurants") if isinstance(data, dict) else None
    if not isinstance(now, list) or len(now) != ORIGINAL_BRANCHES or len(rows) <= ORIGINAL_BRANCHES:
        return data
    original = _exact({**bundled, "restaurants": rows[:ORIGINAL_BRANCHES]})
    if hashlib.sha256(original.encode()).hexdigest() != ORIGINAL_GUIDE:
        return data
    return {**data, "restaurants": now + rows[ORIGINAL_BRANCHES:]}


def snapshot_body(raw: bytes) -> bytes:
    """The guide bytes in a snapshot file, once its header line vouches for them. Raises ValueError."""
    head, sep, body = raw.partition(b"\n")
    if not sep or len(head) > SNAPSHOT_HEADER or not 0 < len(body) <= MAX_GUIDE:
        raise ValueError("not a snapshot")
    if strict_json(head) != {"kind": SNAPSHOT_KIND, "revision": hashlib.sha256(body).hexdigest(), "size": len(body)}:
        raise ValueError("snapshot does not match its header")
    return body


def explore_request(raw: bytes) -> dict | None:
    """Explorer arguments from a POST /api/explore body, or None when it is not exactly one valid request."""
    try:
        msg = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except (ValueError, RecursionError):  # UnicodeDecodeError is a ValueError
        return None
    if not isinstance(msg, dict):
        return None
    if set(msg) == {"vibe"} and isinstance(msg["vibe"], str) and msg["vibe"] in VIBES:
        return msg
    value = msg.get("query")
    if not isinstance(value, str) or any(unicodedata.category(c) in UNPRINTABLE for c in value):
        return None
    # Exactly one optional literal true. Older clients never opt into TypeSafe.
    if len(msg) > 1 and not (len(msg) == 2 and (msg.get("local") is True or msg.get("typesafe") is True)):
        return None
    msg["query"] = value.strip()
    if not 1 <= len(msg["query"]) <= MAX_EXPLORE:
        return None
    return msg


def explore_reply(result: object) -> bytes:
    """The JSON reply for an explorer result. Anything off contract reads as unavailable."""
    if isinstance(result, dict) and result.get("status") in EXPLORE_STATUS:
        direct, related = result.get("direct"), result.get("related")
        if isinstance(direct, list) and isinstance(related, list):
            payload = {"direct": direct[:EXPLORE_LIMIT], "related": related[:EXPLORE_LIMIT],
                       "status": result["status"]}
            try:
                return json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
            except (TypeError, ValueError, RecursionError):
                pass
    return b'{"direct":[],"related":[],"status":"unavailable"}'


def rpc_error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def tool_result(payload: dict, is_error: bool = False) -> dict:
    text = payload["error"] if is_error else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if not is_error:
        result["structuredContent"] = payload
    return result


def check_arg_names(tool: str, args: dict, allowed: tuple) -> None:
    """Reject keys the schema does not list, so a typo such as maxPrice is never silently ignored."""
    unknown = [k for k in args if k not in allowed]
    if not unknown:
        return
    key = str(unknown[0])
    shown = key if len(key) <= 40 else key[:40] + "..."
    def squash(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    hint = next((" Did you mean %s?" % a for a in allowed if squash(a) == squash(key)), "")
    raise ToolError(
        "Unknown argument %r.%s %s accepts %s."
        % (shown, hint, tool, ", ".join(allowed) if allowed else "no arguments")
    )


class MCP:
    def __init__(self, guide: Guide):
        self.tools = {"search_restaurants": guide.search, "get_restaurant": guide.get}
        self.arg_names = {t["name"]: tuple(t["inputSchema"]["properties"]) for t in TOOLS}

    def handle(self, msg) -> tuple[int, dict | None]:
        """Return (HTTP status, JSON-RPC reply or None for 202)."""
        if isinstance(msg, list):
            return 400, rpc_error(None, -32600, "Batch requests are not supported")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return 400, rpc_error(None, -32600, "Invalid Request")
        method = msg.get("method")
        if method is None and ("result" in msg or "error" in msg):
            return 202, None  # a client response, nothing to answer
        if "id" not in msg:
            if isinstance(method, str):
                return 202, None  # notification
            return 400, rpc_error(None, -32600, "Invalid Request")
        rid = msg["id"]
        if isinstance(rid, bool) or not isinstance(rid, (str, int)) or not isinstance(method, str):
            return 400, rpc_error(None, -32600, "Invalid Request")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return 200, rpc_error(rid, -32602, "params must be an object")

        if method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": requested if requested in SUPPORTED_VERSIONS else LATEST_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "valley-table", "title": "Valley Table", "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            fn = self.tools.get(name) if isinstance(name, str) else None
            if fn is None:
                return 200, rpc_error(rid, -32602, "Unknown tool")
            args = params.get("arguments")
            if args is None:
                args = {}
            try:
                if not isinstance(args, dict):
                    raise ToolError("arguments must be an object")
                check_arg_names(name, args, self.arg_names[name])
                result = tool_result(fn(args))
            except ToolError as exc:
                result = tool_result({"error": str(exc)}, is_error=True)
        else:
            return 200, rpc_error(rid, -32601, "Method not found")
        return 200, {"jsonrpc": "2.0", "id": rid, "result": result}


class View:
    """One guide on one local date. A request takes one View and reads nothing else, so
    its reply never mixes two guides or two days."""

    def __init__(self, data: Asset, guide: Guide, mcp: MCP, day: date, summary: dict):
        self.data = data  # the guide's own bytes, served at /api/restaurants
        self.guide = guide
        self.mcp = mcp
        self.day = day
        self.summary = summary
        body = json.dumps(summary, ensure_ascii=False, separators=(",", ":")).encode()
        self.guide_json = Asset(body, "application/json; charset=utf-8")
        self.pages: dict[str, Asset] = {}


class App:
    def __init__(self, root: str, public_url: str, origins: list[str], hours_snapshot: str | None = None):
        self.assets = {}
        for path, (name, ctype) in ASSETS.items():
            with open(os.path.join(root, name), "rb") as fh:
                self.assets[path] = Asset(fh.read(), ctype)
        # Exact fingerprint paths only. The digest is the asset's own ETag, taken from its bytes.
        self.urls = {path: "/assets/%s%s" % (self.assets[path].etag.strip('"'), path) for path in PINNED}
        self.pinned = {url: self.assets[path] for path, url in self.urls.items()}
        home = self.assets["/"]
        self.assets["/"] = Asset(self.pin(home.body.decode()).encode(), home.content_type)
        data = json.loads(self.assets["/api/restaurants"].body)
        self.guide = Guide(data, public_url)
        self.mcp = MCP(self.guide)
        self.origins = frozenset(o.rstrip("/") for o in origins if o)
        # Explore is only for pages served from the public origin, never from another
        # allowed origin, and never judged by Host or forwarded headers.
        parts = urlsplit(self.guide.public_url)
        self.public_origin = "%s://%s" % (parts.scheme, parts.netloc.lower())
        try:
            self.explorer = discovery.Explorer(self.guide, root)
        except Exception as exc:  # a bad index or key turns Explore off, not the site
            sys.stderr.write("explore off: %s\n" % type(exc).__name__)
            self.explorer = None
        self.explore_live = self.explorer is not None and self.explorer.available is True
        # The bundled guide is what every snapshot is checked against. Explore stays on it
        # for good, index, budgets and caches included: a snapshot changes only hours and
        # the guide date, which Explore never reads.
        self._bundled = (data, self.assets["/api/restaurants"], self.guide)
        self._data = self.assets["/api/restaurants"]
        self.snapshot = hours_snapshot
        self._stamp: object = None  # the snapshot file last looked at, good or bad
        self._next_look = 0.0
        self._looking = threading.Lock()
        self._lock = threading.Lock()
        # Bad hours or catalog data fails at startup, not on the first visit.
        self._view = self._build(self._data, self.guide, self.mcp, hours.local_date())
        self.refresh()  # a verified snapshot already in place is served from the first request

    def pin(self, html: str) -> str:
        """The page with each exact script or style reference in its head pointed at the fingerprint path."""
        head, end, rest = html.partition("</head>")
        if not end:
            return html
        head = PINNED_REF.sub(lambda m: '%s="%s"' % (m[1], self.urls.get(m[2], m[2])), head)
        return head + end + rest

    def _build(self, data: Asset, guide: Guide, mcp: MCP, day: date) -> View:
        summary = catalog.summary(guide, day)
        summary["explore"] = self.explore_live
        summary["typesafe"] = self.explore_live and self.explorer.typesafe is True
        summary["food"], picks, proofs = foods.assign(guide, summary["restaurants"])
        for it in summary["restaurants"]:
            it["menuCount"] = guide.index[it["id"]]["menu_count"]
            it["kinds"] = picks[it["id"]]
            it["proof"] = proofs.get(it["id"], {})
        return View(data, guide, mcp, day, summary)

    def view(self) -> View:
        """The guide and today's pages for one request, rebuilt when the local date turns."""
        self.refresh()
        day = hours.local_date()
        with self._lock:
            if self._view.day != day:
                self._view = self._build(self._data, self.guide, self.mcp, day)
            return self._view

    def today(self) -> tuple[dict, Asset, dict[str, Asset]]:
        """The summary, its JSON and the place page cache for today's local date."""
        view = self.view()
        return view.summary, view.guide_json, view.pages

    def place_page(self, rid: str, view: View | None = None) -> Asset | None:
        """The full place page for a known id, or None."""
        view = view or self.view()
        if rid not in view.guide.by_id:
            return None
        page = view.pages.get(rid)
        if page is None:
            page = Asset(self.pin(place.render(view.guide, rid, view.summary)).encode(), "text/html; charset=utf-8")
            view.pages[rid] = page
        return page

    def refresh(self) -> None:
        """Serve the snapshot file's guide once it is new and verified. Anything else keeps the guide in use.

        Without --hours-snapshot this does nothing. At most one thread looks, at most every
        REFRESH_SECONDS, and other requests go on with the guide they have. The new guide,
        its MCP tools and its pages are built first and swapped in together.
        """
        if self.snapshot is None or not self._looking.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if now < self._next_look:
                return
            self._next_look = now + REFRESH_SECONDS
            found = self._read_snapshot()
            if found is None:
                return
            data, guide = found
            mcp = MCP(guide)
            view = self._build(data, guide, mcp, hours.local_date())
            with self._lock:
                self._data, self.guide, self.mcp, self._view = data, guide, mcp, view
            sys.stderr.write("hours snapshot %s in use\n" % data.etag.strip('"'))
        except Exception as exc:  # a missing, damaged or disallowed file never takes the site down
            sys.stderr.write("hours snapshot not used: %s\n" % type(exc).__name__)
        finally:
            self._looking.release()

    def _read_snapshot(self) -> tuple[Asset, Guide] | None:
        """The verified guide in the snapshot file, or None when the file is the one last looked at.

        Raises when the file is missing, oversized, damaged, differs from the bundled
        guide in anything but weekly hours and the guide date, or moves the guide date
        without a real hours change. Each such file is reported
        once. A file counts as looked at only after its bytes were read, so a read that
        fails is tried again at the next look.

        A snapshot of the pinned original guide is first completed with the branches the
        bundle has added since, then held to the same rules. It says nothing about those
        branches, so it never replaces a guide in use that has newer hours for them.
        """
        try:
            # Never waits on a pipe or device put where the file should be.
            fd = os.open(self.snapshot, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            if self._stamp == "missing":
                return None
            self._stamp = "missing"
            raise
        try:
            st = os.fstat(fd)
            stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)
            if stamp == self._stamp:
                return None
            if not stat.S_ISREG(st.st_mode) or st.st_size > SNAPSHOT_HEADER + 1 + MAX_GUIDE:
                self._stamp = stamp  # what it is will not change on a second look
                raise ValueError("not a snapshot file")
            with open(fd, "rb", closefd=False) as fh:
                raw = fh.read(SNAPSHOT_HEADER + 2 + MAX_GUIDE)
            self._stamp = stamp
        finally:
            os.close(fd)
        body = snapshot_body(raw)
        bundled, asset, guide = self._bundled
        if body == asset.body:
            return asset, guide  # back on the bundled guide, as after a rollback to it
        given = strict_json(body)
        data = completed(bundled, given)
        changed = hours_changes(bundled, data)
        if data is not given:
            if self._data is not asset:
                added = _hours_of(json.loads(self._data.body))[ORIGINAL_BRANCHES:]
                if _exact(added) != _exact(_hours_of(bundled)[ORIGINAL_BRANCHES:]):
                    raise ValueError("snapshot lacks branches whose hours changed")
            if _exact(data) == _exact(bundled):
                return asset, guide  # the original guide itself, as after a rollback to it
            body = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
            if len(body) > MAX_GUIDE:
                raise ValueError("completed guide is too large")
        # The guide date moves only together with a real hours change. Against the
        # bundled guide that means some branch's hours differ from it.
        if not changed and _exact(data.get("updated")) != _exact(bundled.get("updated")):
            raise ValueError("guide date changed without an hours change")
        # Against a snapshot already in use it means the hours are not simply the ones
        # being served under a later day. Other hours, corrected or reverted, are welcome,
        # and so is a return to an earlier snapshot, whose day is not later.
        if self._data is not asset:
            current = json.loads(self._data.body)
            was, day = current.get("updated"), data.get("updated")
            if (isinstance(was, str) and isinstance(day, str) and day > was
                    and _exact(_hours_of(data)) == _exact(_hours_of(current))):
                raise ValueError("guide date advanced without an hours change")
        return Asset(body, asset.content_type), Guide(data, self.guide.public_url)


class Handler(BaseHTTPRequestHandler):
    server_version = "ValleyTable"
    sys_version = ""
    timeout = SOCKET_TIMEOUT
    app: App  # set by make_server

    # -- plumbing -----------------------------------------------------------

    def version_string(self):
        return self.server_version

    def log_request(self, code="-", size="-"):
        path = (getattr(self, "path", "") or "").split("?", 1)[0][:200]
        method = getattr(self, "command", "") or "-"
        sys.stderr.write("%s %s %s %s\n" % (self.log_date_time_string(), method, path, code))

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send(code, ("%s\n" % (message or "Error")).encode(), "text/plain; charset=utf-8")

    def send(self, status, body=b"", content_type=None, headers=None, *, guide_page=False):
        self.send_response(status)
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        location = "(self)" if guide_page else "()"
        self.send_header("Permissions-Policy", f"camera=(), microphone=(), geolocation={location}, payment=(), usb=()")
        if content_type:
            self.send_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if status != 304:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and getattr(self, "command", None) != "HEAD" and status != 304:
            self.wfile.write(body)

    def send_json(self, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send(status, body, "application/json", {"Cache-Control": "no-store"})

    def send_asset(self, asset: Asset, status: int = 200, cache: str = "no-cache"):
        guide_page = asset is self.app.assets["/"]
        headers = {"Cache-Control": cache, "Vary": "Accept-Encoding"}
        if status == 200:
            headers["ETag"] = asset.etag
            tags = [t.strip() for t in self.headers.get("If-None-Match", "").split(",")]
            if asset.etag in tags or "*" in tags:
                return self.send(304, headers=headers, guide_page=guide_page)
        body = asset.body
        if asset.gzipped is not None and self._accepts_gzip():
            body = asset.gzipped
            headers["Content-Encoding"] = "gzip"
        self.send(status, body, asset.content_type, headers, guide_page=guide_page)

    def _accepts_gzip(self) -> bool:
        for part in self.headers.get("Accept-Encoding", "").split(","):
            name, _, params = part.strip().partition(";")
            if name.strip().lower() == "gzip":
                return params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
        return False

    def _path(self) -> str:
        return (getattr(self, "path", "") or "").split("?", 1)[0].split("#", 1)[0]

    # -- methods ------------------------------------------------------------

    def do_GET(self):
        path = self._path()
        if path == "/healthz":
            return self.send(200, b"ok\n", "text/plain; charset=utf-8", {"Cache-Control": "no-store"})
        if path in POST_ONLY:
            return self.send(405, b"Use POST\n", "text/plain; charset=utf-8", {"Allow": "POST"})
        if path == "/api/search":
            return self.search()
        if path == "/api/guide":
            return self.send_asset(self.app.view().guide_json)
        if path == "/api/restaurants":
            return self.send_asset(self.app.view().data)
        if path.startswith("/place/"):
            try:
                page = self.app.place_page(unquote(path[len("/place/") :]))
            except Exception as exc:  # a render bug must not hang up silently
                self.log_message("place error %s", type(exc).__name__)
                return self.send(500, b"Internal error\n", "text/plain; charset=utf-8")
            if page is None:
                return self.send(404, b"Not found\n", "text/plain; charset=utf-8")
            return self.send_asset(page)
        if path.startswith("/assets/"):
            # A stale or unknown fingerprint is never answered with other bytes, and is not kept.
            asset = self.app.pinned.get(path)
            if asset is None:
                return self.send(404, b"Not found\n", "text/plain; charset=utf-8", {"Cache-Control": "no-store"})
            return self.send_asset(asset, cache=IMMUTABLE)
        asset = self.app.assets.get(path)
        if asset is None:
            return self.send(404, b"Not found\n", "text/plain; charset=utf-8")
        return self.send_asset(asset)

    do_HEAD = do_GET

    def search(self):
        """GET /api/search?q=words. The same matcher as search_restaurants, without filters or paging."""
        try:
            params = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=8)
        except ValueError:
            return self.send_json(400, {"error": "Bad query string"})
        values = params.get("q") or [""]
        query = values[0].strip()
        if len(values) > 1 or len(query) > MAX_QUERY:
            return self.send_json(400, {"error": "Give one q of at most %d characters" % MAX_QUERY})
        return self.send_json(200, self.app.view().guide.query_matches(query))

    def _body(self, limit: int, fail) -> bytes | None:
        """The request body, or None after fail(status, message) has answered.

        Size checks come first. A bounded body is then read in full so a rejection
        after this never leaves unread bytes that would reset the connection.
        """
        length = self.headers.get("Content-Length")
        if length is None or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            fail(411, "Content-Length required")
            return None
        try:
            size = int(length)
        except ValueError:
            size = -1
        if size < 0 or size > limit:
            self.close_connection = True
            fail(400 if size < 0 else 413, "Invalid Content-Length" if size < 0 else "Request body too large")
            return None
        return self.rfile.read(size)

    def explore(self):
        """POST /api/explore from a page of this site, with one query or one vibe."""
        def fail(status, message):
            self.send_json(status, {"error": message})

        raw = self._body(EXPLORE_BODY, fail)
        if raw is None:
            return
        if self.path != "/api/explore":
            return fail(400, "No query string")
        # Only a same-origin page may spend a paid lookup. Browsers always send Origin on POST.
        origins = self.headers.get_all("Origin") or []
        site = self.headers.get("Sec-Fetch-Site")
        if origins != [self.app.public_origin] or site not in (None, "same-origin"):
            return fail(403, "Origin not allowed")
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return fail(415, "Content-Type must be application/json")
        args = explore_request(raw)
        if args is None:
            return fail(400, "Send one query of 1 to %d characters or one known vibe" % MAX_EXPLORE)
        result = None
        if self.app.explorer is not None:
            try:
                result = self.app.explorer.explore(**args)
            except Exception as exc:  # the visitor still gets an answer
                self.log_message("explore error %s", type(exc).__name__)
        self.send(200, explore_reply(result), "application/json", {"Cache-Control": "no-store"})

    def do_POST(self):
        path = self._path()
        if path == "/api/explore":
            return self.explore()
        if path != "/mcp":
            return self.send(404, b"Not found\n", "text/plain; charset=utf-8")
        raw = self._body(MAX_BODY, lambda status, message: self.send_json(status, rpc_error(None, -32600, message)))
        if raw is None:
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/") not in self.app.origins:
            return self.send_json(403, rpc_error(None, -32600, "Origin not allowed"))
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version not in SUPPORTED_VERSIONS:
            return self.send_json(400, rpc_error(None, -32600, "Unsupported MCP-Protocol-Version"))
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self.send_json(415, rpc_error(None, -32600, "Content-Type must be application/json"))
        try:
            msg = json.loads(raw)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self.send_json(400, rpc_error(None, -32700, "Parse error"))
        try:
            status, reply = self.app.view().mcp.handle(msg)
            body = None if reply is None else json.dumps(reply, separators=(",", ":")).encode()
        except Exception as exc:  # never hang up silently
            self.log_message("mcp error %s", type(exc).__name__)
            return self.send_json(500, rpc_error(None, -32603, "Internal error"))
        if body is None:
            return self.send(202)
        return self.send(status, body, "application/json", {"Cache-Control": "no-store"})

    def _not_allowed(self):
        allow = "POST" if self._path() in POST_ONLY else "GET, HEAD"
        self.send(405, b"Method not allowed\n", "text/plain; charset=utf-8", {"Allow": allow})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max_connections)

    def process_request(self, request, client_address):
        self._slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_server(root: str, host: str, port: int, public_url: str, origins: list[str],
                hours_snapshot: str | None = None) -> Server:
    app = App(root, public_url, origins, hours_snapshot)
    handler = type("BoundHandler", (Handler,), {"app": app})
    return Server((host, port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--hours-snapshot", metavar="FILE",
                        help="serve the verified hours snapshot in FILE when it is valid (default: bundled data only)")
    args = parser.parse_args()
    public_url = os.environ.get("PUBLIC_URL", "https://mcallen.garz.ai")
    origins = os.environ.get("ALLOWED_ORIGINS", public_url).split(",")
    server = make_server(args.root, args.host, args.port, public_url, [o.strip() for o in origins],
                         args.hours_snapshot)
    sys.stderr.write("Valley Table listening on %s:%d\n" % (args.host, args.port))
    server.serve_forever()


if __name__ == "__main__":
    main()
