"""Explore: dish suggestions from checked menus for Valley Table.

Explorer(guide, root).explore(query=..., vibe=..., local=..., typesafe=...) returns
{"direct": [...], "related": [...], "status": ...}. Each element is
{"id": place id, "item": one checked menu item with its source and anchor}.

How to read a result:
* direct holds checked menu items that match the phrase as the ordinary search
  matches it (guide.find). Direct items always come first.
* related holds suggestions drawn only from checked menu item titles and their
  stated cooking methods. Food words, food families (FOODS), weather cues
  (CUES) and cooking methods in the phrase first narrow the candidates, and a
  stated method must be on the same dish. A chicken burger (CHICKEN_BURGER)
  also relates to chicken sandwiches under the same methods and other foods;
  a plain burger does not. A vibe button, or a phrase that only
  names a vibe, picks titles from the fixed food lists in VIBES. Other phrases
  are ranked by an embedding of each title and its stated methods when live
  ranking is on, and otherwise locally: a title that is the whole phrase
  (after ALIASES such as "aros de cebolla" for onion rings) first, then by the
  phrase's words found in the dish's main food, then anywhere in the title.
  Nothing here reads descriptions, reviews, prices or anything about a venue,
  so a suggestion says nothing about ambience, amenities, price, or whether a
  dish suits a diet or an allergy. A phrase that excludes something or asks
  about a diet, allergy or safety (refused) gets no direct and no related
  list, and is never sent to the provider: a search cannot honor "no pork",
  and its words could match a street or name instead. A phrase with another
  restriction, one about ambience only, or one with no word found in a title
  gets no related list. Drinks are suggested only when the phrase asks for one.
* Each list holds at most MAX_RESULTS items, one per brand (or per place with
  no brand), and a brand in direct is not repeated in related. Among equally
  good items a priced one wins. Older sample prices never appear.
* status "ok" means a live ranking ran. "local" means nothing left the server.
  "unavailable" means live ranking is off and nothing local was found, or the
  embedding failed. "limited" means it was rate limited. On an embedding
  failure related holds the local ranking. After a successful live ranking,
  typesafe=True allows Jev to remove non-exact suggestions. A failed screen
  leaves that ranking and its status alone.
* Both lists read the whole phrase (the server bounds it to 120 characters),
  not just the first words ordinary search keeps, so a method or food named
  late in a long phrase still narrows them.

corpus(guide) gives the exact texts embedded for the index, in order.
Standard library only. This module never imports the server.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sys
import threading
import time
import unicodedata
from typing import NamedTuple

import place
import semantic

MAX_RESULTS = 12
REPORT_EVERY = 20  # completed live ranking attempts per anonymous summary

# Live ranking thresholds (cosine similarity). Tune against the built index.
MIN_FOOD = 0.35  # the phrase names a food or a cooking method
MIN_OPEN = 0.45  # no food named, so the bar is higher
MARGIN = 0.15  # drop items this far below the best one
TIE_DIGITS = 3  # scores equal to this many digits count as equivalent

# Each vibe: (menu title terms in priority order, phrases that name the vibe).
# Terms and phrases are folded words. A trailing s or es is ignored when matching.
VIBES = {
    "comfort": (
        ("pot pie", "mac cheese", "macaroni", "soup", "sopa", "caldo", "menudo", "pozole", "posole",
         "chicken noodle", "stew", "guiso", "carne guisada", "chili", "ramen", "pho", "brisket", "bbq",
         "barbecue", "ribs", "costilla", "meatloaf", "chicken fried steak", "grilled cheese",
         "biscuits gravy", "enchilada", "tamal", "tamale", "fideo", "barbacoa"),
        ("comfort", "comforting", "hearty", "homestyle", "home style", "homemade", "home cooking",
         "rainy day", "cold day", "casero", "casera", "reconfortante", "calientito", "calientita",
         "dia frio", "dia de lluvia"),
    ),
    "share": (
        ("nachos", "platter", "sampler", "pizza", "parrillada", "botana", "charola", "family pack",
         "family meal", "party pack", "tray", "bucket", "queso fundido", "charcuterie", "for two",
         "for 2", "para dos", "para 2"),
        ("share", "sharing", "shareable", "group", "crowd", "party", "family style", "compartir",
         "grupo", "fiesta", "botanear"),
    ),
    "sweet": (
        ("dessert", "postre", "cake", "pastel", "cheesecake", "flan", "tres leches", "churro", "brownie",
         "cookie", "ice cream", "helado", "sundae", "apple pie", "pecan pie", "key lime pie", "cobbler",
         "crepe", "pan dulce", "concha", "donut", "cinnamon roll", "milkshake", "shake", "raspa",
         "mangonada", "paleta", "nieve", "tiramisu", "creme brulee", "pudding", "banana split"),
        ("sweet tooth", "something sweet", "sweet", "dessert", "postre", "dulce", "antojo dulce"),
    ),
    "date": (
        ("steak", "ribeye", "rib eye", "filet", "filete", "sirloin", "t bone", "short rib", "sushi",
         "sashimi", "nigiri", "salmon", "sea bass", "lobster", "langosta", "scallop", "oyster", "ostion",
         "pasta", "risotto", "carpaccio", "tartare", "lamb", "cordero", "fondue", "tapas", "charcuterie",
         "tiramisu", "creme brulee", "cheesecake", "chocolate cake"),
        ("date night", "date", "romantic", "romantico", "romantica", "cita", "anniversary",
         "aniversario", "special occasion", "ocasion especial"),
    ),
    "brunch": (
        ("brunch", "breakfast", "desayuno", "pancake", "hotcake", "waffle", "french toast",
         "pan frances", "chilaquiles", "huevos", "eggs", "omelet", "omelette", "benedict", "migas",
         "machacado", "avocado toast", "biscuits gravy", "crepe"),
        ("brunch", "breakfast", "desayuno", "desayunar", "almuerzo"),
    ),
}
VIBE_TERMS = {v: terms for v, (terms, _) in VIBES.items()}
# A title with one of these words is not that vibe ("crab cake" is not dessert).
VIBE_EXCLUDE = {
    "sweet": ("chicken", "pollo", "beef", "pork", "shrimp", "crab", "fish", "salmon", "potato", "rice"),
    "date": ("fries", "taco", "burrito", "quesadilla", "sandwich", "torta", "philly", "sub", "nachos"),
}
# Food families beyond the server's concepts, terms in priority order. A phrase
# naming one only relates to titles from that family, so "sopa" never brings back a burger.
FOODS = {
    "soup": ("soup", "sopa", "caldo", "menudo", "pozole", "posole", "pho", "ramen", "chowder", "stew",
             "guiso", "consome", "consomme", "bisque", "gumbo", "chili"),
    "dessert": VIBE_TERMS["sweet"],
    "breakfast": VIBE_TERMS["brunch"],
    "pasta": ("pasta", "spaghetti", "lasagna", "fettuccine", "alfredo", "penne", "ravioli", "macaroni",
              "mac cheese"),
    "pizza": ("pizza", "calzone", "stromboli"),
    "sushi": ("sushi", "sashimi", "nigiri", "maki"),
    "steak": ("steak", "ribeye", "rib eye", "sirloin", "filet", "t bone", "arrachera", "carne asada",
              "fajita"),
    "salad": ("salad", "ensalada"),
    "noodle": ("noodle", "fideo", "ramen", "pho", "udon", "lo mein", "chow mein", "pad thai"),
    "sandwich": ("sandwich", "torta", "hoagie", "po boy", "panini"),
    "bbq": ("bbq", "barbecue", "brisket", "ribs", "costilla", "pulled pork", "sausage"),
    "seafood": ("seafood", "marisco", "ceviche", "oyster", "ostion", "crab", "cangrejo", "lobster",
                "langosta", "octopus", "pulpo", "coctel", "calamari", "scallop", "salmon", "tuna", "atun"),
    "antojito": ("burrito", "quesadilla", "enchilada", "tamal", "tamale", "gordita", "flauta", "tostada",
                 "sope", "empanada", "pupusa", "elote", "nachos"),
}
FOOD_EXCLUDE = {"dessert": VIBE_EXCLUDE["sweet"]}
# Weather words that point to a food family ("soup for a rainy day").
CUES = {
    "soup": ("rainy", "rain", "lluvia", "lluvioso", "chilly", "cold day", "cold night", "cold weather",
             "dia frio", "noche fria"),
}
# Words for one food in either language, read as the English words on both
# phrases and titles. Whole words only, so "parm" never matches "parmesan" by prefix here.
ALIASES = {
    "aros de cebolla": "onion rings", "aro de cebolla": "onion ring", "cebolla": "onion",
    "platano": "banana", "platanos": "bananas", "durazno": "peach", "duraznos": "peaches",
    "ajo": "garlic", "miel": "honey", "parm": "parmesan", "parmesano": "parmesan",
    "fresa": "strawberry", "fresas": "strawberries",
}
ALIAS_RUNS = sorted(((tuple(k.split()), v.split()) for k, v in ALIASES.items()), key=lambda kv: -len(kv[0]))
# A phrase naming a chicken burger also relates to chicken sandwiches, in related
# only. It is read again with "sandwich" for the burger, so methods and other foods still apply.
CHICKEN_BURGER = ("chicken burger", "chicken hamburger", "hamburguesa de pollo", "hamburguesa pollo")
SANDWICH = "sandwich"
# A title naming a drink is suggested only when the phrase names one too.
DRINKS = (
    "drink", "bebida", "refresco", "soda", "tea", "coffee", "cafe", "latte", "espresso", "cappuccino",
    "lemonade", "limonada", "agua", "horchata", "jamaica", "juice", "jugo", "smoothie", "licuado", "beer",
    "cerveza", "michelada", "margarita", "wine", "vino", "cocktail", "mojito", "coke", "sprite", "water",
)
# Restrictions and negations. The guide cannot promise what a dish lacks.
RESTRICTIONS = frozenset(
    "no not without sin free avoid allergy allergic allergies alergia alergico alergica intolerant "
    "intolerance gluten celiac celiaco dairy lactose lactosa nut nuts peanut peanuts cacahuate nuez "
    "vegan vegano vegana vegetarian vegetariano vegetariana halal kosher keto diabetic diabetico "
    "healthy saludable low carb carbs sugarless safe pescatarian paleo organic sodium allergen "
    "allergens except excluding exclude nothing never nunca nada ni hate dislike don dont isn doesn".split()
)
# Exclusions and diet, allergy or safety words, in English and Spanish. A phrase
# with one (or its plural) gets nothing at all; see refused(). Food words such as
# "peanut" stay out, so "peanut butter pie" still works, and "don" counts only
# as "don't", so a name such as "Don Pedro" does not.
REFUSE_WORDS = frozenset(
    "no not without sin free avoid except excepto excluding exclude nothing never nunca nada ni hate "
    "dislike dont doesnt isnt cant wont libre menos allergy allergies allergic allergen alergia alergico "
    "alergica intolerant intolerance intolerancia gluten celiac celiaco celiaca lactose lactosa vegan "
    "vegano vegana vegetarian vegetariano vegetariana pescatarian halal kosher keto paleo diabetic "
    "diabetico diabetica healthy saludable safe seguro segura sugarless sodium carb".split()
)
REFUSE_RUNS = ("don t", "doesn t", "isn t", "can t", "won t")
# Ambience, amenities and price. Dish titles say nothing about these.
AMBIENCE = frozenset(
    "quiet loud patio terrace terraza view vista music musica live parking wifi outdoor outdoors rooftop "
    "ambience ambiance ambiente atmosphere vibe vibes decor kid kids dog dogs pet pets wheelchair "
    "accessible open late cheap barato barata affordable expensive fancy elegant elegante bar bars "
    "reservation reservations tv tvs".split()
)
# Words that carry no food meaning on their own, including common menu filler.
GENERIC = frozenset(
    "a an the of for to me my i we us some something anything algo good great best nice tasty bueno "
    "buena rico rica mejor food comida eat comer hungry hambre place places restaurant restaurants "
    "restaurante near cerca recommend want quiero dinner lunch cena comida meal today tonight hoy "
    "de la el los las un una para que with con and y or o in en please really very lots like love "
    "craving crave antojo antoja se kind type try get spot special house combo plate order style classic "
    "original regular large small medium big mini half whole fresh new favorite signature famous "
    "traditional dish dishes plato orden especial casa grande chico menu item items".split()
)
JOINERS = frozenset(("and", "y", "n"))
# Titles that are add-ons, sides or kids' portions are never suggested.
SKIP_FIRST = frozenset(("side", "sides", "add", "extra", "substitute", "upgrade"))
SKIP_ANY = frozenset(("kid", "kids", "nino", "ninos"))


def fold(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def alias(toks: list[str]) -> list[str]:
    """Folded words with joiners dropped and ALIASES read as their English words."""
    toks = [t for t in toks if t not in JOINERS]
    out, i = [], 0
    while i < len(toks):
        for run, words in ALIAS_RUNS:
            if tuple(toks[i : i + len(run)]) == run:
                out += words
                i += len(run)
                break
        else:
            out.append(toks[i])
            i += 1
    return out


def tokens(text: str) -> list[str]:
    return alias(re.findall(r"\w+", fold(text)))


def stem(word: str) -> str:
    """A word without a plural ending, so "peaches" meets "peach"."""
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes", "oes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def has(toks: list[str], phrase: str) -> bool:
    """The phrase appears as a run of whole words, ignoring a trailing s or es."""
    want = phrase.split()
    n = len(want)
    return any(
        all(a == b or a == b + "s" or a == b + "es" for a, b in zip(toks[i : i + n], want))
        for i in range(len(toks) - n + 1)
    )


def has_any(toks: list[str], phrases) -> bool:
    return any(has(toks, p) for p in phrases)


def ranks(toks: list[str], table: dict, exclude: dict) -> dict:
    """Name -> index of the first of its terms in these words, for each entry of table that applies."""
    out = {}
    for name, terms in table.items():
        if has_any(toks, exclude.get(name, ())):
            continue
        hit = next((i for i, t in enumerate(terms) if has(toks, t)), None)
        if hit is not None:
            out[name] = hit
    return out


def refused(query: str) -> bool:
    """The phrase excludes something or asks about a diet, allergy or safety, which titles cannot answer."""
    toks = tokens(query)
    return any(t in REFUSE_WORDS or stem(t) in REFUSE_WORDS for t in toks) or has_any(toks, REFUSE_RUNS)


def checked_items(guide):
    """(record, item) for every checked menu item with a row on its place page, in guide order."""
    for r in guide.ordered:
        for it in guide.index[r["id"]]["items"]:
            if it["kind"] == "menu" and it["anchor"]:
                yield r, it


def describe(it: dict) -> str:
    """The text embedded for one item: its exact title and any stated methods."""
    return "%s (%s)" % (it["dish"], ", ".join(it["methods"])) if it["methods"] else it["dish"]


def corpus(guide) -> list[str]:
    """The exact ordered texts passed to Embeddings, one per checked item."""
    return [describe(it) for _, it in checked_items(guide)]


def element(rid: str, it: dict) -> dict:
    return {"id": rid, "item": {
        "dish": it["dish"], "price": it["price"], "methods": list(it["methods"]), "source": it["source"],
        "channel": it["channel"], "checked": it["checked"], "kind": "menu", "anchor": it["anchor"],
    }}


def result(direct, related: list, status: str) -> dict:
    return {"direct": [element(rid, it) for rid, it in direct], "related": related, "status": status}


def firsts(entries) -> list[dict]:
    """The first entry of each brand, up to MAX_RESULTS."""
    out, seen = [], set()
    for e in entries:
        if e["key"] not in seen and len(out) < MAX_RESULTS:
            seen.add(e["key"])
            out.append(e)
    return out


def elements(entries) -> list[dict]:
    return [element(e["rid"], e["it"]) for e in entries]


class Plan(NamedTuple):
    """What a phrase asks for: parsed query, families, vibes, word stems and limits."""
    q: object
    foods: list
    vibes: list
    key: frozenset  # stems of the phrase's food concepts and other content words
    mods: frozenset  # stems of its content words that are not food concepts
    drink: bool
    floor: float
    alt: object = None  # the phrase with a sandwich for its chicken burger, or None


def ranking_tag(query: str, typesafe: bool) -> bytes:
    """Both parsers read folded words. Providers casefold but keep accents."""
    inputs = (re.findall(r"\w+", fold(query)), semantic.normalize(query), typesafe)
    return hashlib.sha256(json.dumps(inputs).encode()).digest()


class Ranking(NamedTuple):
    """References into one read-only guide before Jev. Never retain a phrase or a reply."""
    direct: tuple[tuple[str, dict], ...]
    related: tuple[dict, ...]
    exact: frozenset[int]  # whole-title positions exempt from screening


class Timings:
    """Wall time includes provider waits. Discard each batch after reporting."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = self._misses = 0
        self._hit_ms = self._miss_ms = 0.0

    def record(self, started: float, *, hit: bool) -> None:
        elapsed_ms = 1000 * (time.monotonic() - started)
        with self._lock:
            if hit:
                self._hits += 1
                self._hit_ms += elapsed_ms
            else:
                self._misses += 1
                self._miss_ms += elapsed_ms
            if self._hits + self._misses < REPORT_EVERY:
                return
            summary = (f"similar dishes ranking_hits={self._hits} hit_ms={self._hit_ms:.1f} "
                       f"ranking_misses={self._misses} miss_ms={self._miss_ms:.1f}\n")
            self._hits = self._misses = 0
            self._hit_ms = self._miss_ms = 0.0
        try:
            sys.stderr.write(summary)
        except Exception:  # a failed report must not discard the completed ranking
            pass


class Explorer:
    def __init__(self, guide, root: str):
        self.guide = guide
        self.Query = guide.query_type
        self._stems: dict[str, str] = {}
        self.entries = []
        for order, (r, it) in enumerate(checked_items(guide)):
            toks = tokens(it["dish"])
            foods = ranks(toks, FOODS, FOOD_EXCLUDE)
            self.entries.append({
                "rid": r["id"], "key": place.group_key(r), "it": it, "toks": toks, "order": order,
                "skip": bool(toks and toks[0] in SKIP_FIRST) or bool(SKIP_ANY.intersection(toks)),
                "vibes": ranks(toks, VIBE_TERMS, VIBE_EXCLUDE), "foods": foods,
                "drink": has_any(toks, DRINKS) and "dessert" not in foods,
                "stems": self.stems(toks), "head": self.stems(alias(it["head"])),
            })
        try:
            self.embeddings = semantic.Embeddings(root, corpus(guide))
        except Exception:  # a missing or stale index leaves live ranking off, never the site
            self.embeddings = None
        self.jev = semantic.Jev(self.embeddings) if self.available else None
        self._rankings = semantic.Cache()
        self._timings = Timings()

    @property
    def available(self) -> bool:
        return bool(self.embeddings is not None and self.embeddings.available)

    def word_stem(self, t: str) -> str:
        """One word's stem: a food word as its concept, a method or filler word as ""."""
        q = self.Query(t)
        return stem(q.concepts[0]) if q.concepts else stem(t) if q.words else ""

    def stems(self, toks: list[str]) -> frozenset:
        """Stems of the content words of menu titles, cached. Not for visitor phrases."""
        out = set()
        for t in toks:
            s = self._stems.get(t)
            if s is None:
                s = self._stems[t] = self.word_stem(t)
            if s:
                out.add(s)
        return frozenset(out)

    @property
    def typesafe(self) -> bool:
        return bool(self.available and self.jev and self.jev.available)

    def explore(self, *, query: str | None = None, vibe: str | None = None, local: bool = False,
                typesafe: bool = False) -> dict:
        if vibe is not None:
            if vibe not in VIBES:
                return result([], [], "local")
            cands = [e for e in self.entries if vibe in e["vibes"] and not e["skip"]]
            return result([], self.by_vibe(cands, [vibe]), "local")

        started = time.monotonic()
        query = (query or "").strip()
        if refused(query):  # before any search or provider call, whether or not live ranking is on
            return result([], [], "local")
        live = not local and self.available
        if live:
            tag = ranking_tag(query, typesafe)
            cached = self._rankings.get(tag)
            if cached is not None:
                out = self.live_result(query, typesafe, cached)
                self._timings.record(started, hit=True)
                return out

        picks = self.direct(query)
        direct = tuple(list(picks.values())[:MAX_RESULTS])
        taken = set(list(picks)[:MAX_RESULTS])
        p = self.plan(query)
        cands = [e for e in self.entries if e["key"] not in taken and self.fits(e, p)] if p else []
        if not cands:
            return result(direct, [], "local")
        if not live:
            related = self.by_local(cands, p)
            return result(direct, related, "local" if local or related else "unavailable")
        scores, status = self.scores(query, cands)
        if scores is None:
            out = result(direct, self.by_local(cands, p), status)
        else:
            related = self.by_score(cands, scores, None if p.vibes else p.floor, p.key)
            exact = frozenset(e["order"] for e in related if self.exact(e, p.key))
            ranking = Ranking(direct, tuple(related), exact)
            self._rankings.store(tag, ranking)
            out = self.live_result(query, typesafe, ranking)
        self._timings.record(started, hit=False)
        return out

    def live_result(self, query: str, typesafe: bool, ranking: Ranking) -> dict:
        """Only Jev caches decisions. A failed check can run again on a ranking hit."""
        related = ranking.related
        if typesafe and self.typesafe:
            related = self.screen(query, related, ranking.exact)
        return result(ranking.direct, elements(related), "ok")

    def screen(self, query: str, related: tuple[dict, ...], exact: frozenset[int]) -> tuple[dict, ...]:
        """Screen the final shortlist only. Keep whole-title matches, including aliases."""
        def label(e):
            return e["it"]["dish"], tuple(sorted(e["it"]["methods"]))

        labels = list(dict.fromkeys(label(e) for e in related if e["order"] not in exact))
        if not labels:
            return related
        try:
            rejected = self.jev.rejected(query, labels)
        except Exception:  # quota, timeout or a bad reply leaves every suggestion in place
            return related
        return tuple(e for e in related if label(e) not in rejected)

    def direct(self, query: str) -> dict:
        """Brand key -> (id, item) for exact checked matches, in search order, preferring a priced item."""
        picks = {}
        for r, hits in self.guide.find(query, limit=None):
            menu = [h for h in hits if h["kind"] == "menu" and h["anchor"]]
            if not menu:
                continue
            h = next((h for h in menu if h["price"] is not None), menu[0])
            key = place.group_key(r)
            if key not in picks or (picks[key][1]["price"] is None and h["price"] is not None):
                picks[key] = (r["id"], h)
        return picks

    def plan(self, query: str) -> Plan | None:
        """What the phrase asks for, or None when it should get no related list."""
        toks = tokens(query)
        if not toks or RESTRICTIONS.intersection(toks):
            return None
        q = self.Query(" ".join(toks), limit=None)
        foods = [f for f in FOODS if has_any(toks, FOODS[f])]
        foods += [f for f in CUES if f not in foods and has_any(toks, CUES[f])]
        vibes = [] if q.concepts else [v for v, (_, phrases) in VIBES.items() if has_any(toks, phrases)]
        # Words that only name a vibe or the weather are not dish words.
        cues = [p for f in CUES for p in CUES[f]] + ([] if q.concepts else [p for _, ps in VIBES.values() for p in ps])
        said = {w for p in cues if has(toks, p) for w in p.split()}
        words = [w for w in q.words if w not in GENERIC and w not in AMBIENCE and w not in said]
        food = bool(q.concepts or q.methods or foods)
        if not (food or vibes or words):
            return None
        mods = frozenset(stem(w) for w in words)
        alt = None
        if has_any(toks, CHICKEN_BURGER):
            alt = self.Query(" ".join(SANDWICH if self.word_stem(t) == "burger" else t for t in toks), limit=None)
        return Plan(q, foods, vibes, mods | {stem(c) for c in q.concepts}, mods, has_any(toks, DRINKS),
                    MIN_FOOD if food else MIN_OPEN, alt)

    @staticmethod
    def allows(q, it: dict, dish_words: list[str]) -> bool:
        """Stated methods on the dish's main food, and every food concept and dish word in the title."""
        return (not q.methods or q.dish_hit(it, dish_words)) and q.covers(it["toks"], dish_words)

    @classmethod
    def fits(cls, e: dict, p: Plan) -> bool:
        """The explicit methods, foods and vibes in the phrase allow this item. Applied before ranking."""
        if e["skip"] or (e["drink"] and not p.drink):
            return False
        if not (cls.allows(p.q, e["it"], []) or (p.alt is not None and cls.allows(p.alt, e["it"], [SANDWICH]))):
            return False
        if p.foods:
            return any(f in e["foods"] for f in p.foods)
        return not p.vibes or any(v in e["vibes"] for v in p.vibes)

    def scores(self, query: str, cands: list[dict]):
        """Similarities by original menu position, or (None, status) on failure."""
        positions = [e["order"] for e in cands]
        try:
            scores = list(self.embeddings.nearest(query, positions))
        except semantic.Limited:
            return None, "limited"
        except Exception:
            return None, "unavailable"
        if len(scores) != len(positions) or not all(
                isinstance(s, (int, float)) and math.isfinite(s) for s in scores):
            return None, "unavailable"
        return dict(zip(positions, scores)), "ok"

    @staticmethod
    def exact(e: dict, key: frozenset) -> bool:
        """The title is the phrase's dish word for word, aliases and plurals aside."""
        return bool(key) and e["stems"] == key

    @classmethod
    def by_local(cls, cands: list[dict], p: Plan) -> list[dict]:
        """Rank without the provider: whole-title match, words in the main food, words anywhere, family order."""
        if p.vibes and not p.foods and not p.key:
            return cls.by_vibe(cands, p.vibes)
        # With no food, family or vibe named, a title must hold at least half the phrase's words.
        lexical = bool(p.mods) and not (p.q.concepts or p.foods or p.vibes)
        ranked = []
        for e in cands:
            if lexical and 2 * len(p.mods & e["stems"]) < len(p.mods):
                continue
            order = [e["foods"][f] for f in p.foods if f in e["foods"]] or [
                e["vibes"][v] for v in p.vibes if v in e["vibes"]]
            ranked.append(((not cls.exact(e, p.key), -len(p.key & e["head"]), -len(p.key & e["stems"]),
                            min(order, default=0), e["it"]["price"] is None, e["order"]), e))
        ranked.sort(key=lambda x: x[0])
        return elements(firsts(e for _, e in ranked))

    @classmethod
    def by_score(cls, cands: list[dict], scores: dict[int, float], floor: float | None, key: frozenset) -> list[dict]:
        """Whole-title matches first, then best by similarity. A floor of None keeps every candidate."""
        ranked = sorted(cands, key=lambda e: (not cls.exact(e, key), -round(scores[e["order"]], TIE_DIGITS),
                                              e["it"]["price"] is None, e["order"]))
        if floor is not None:
            rest = [e for e in ranked if not cls.exact(e, key)]
            best = scores[rest[0]["order"]] if rest else 0.0
            ranked = [e for e in ranked if cls.exact(e, key) or scores[e["order"]] >= max(floor, best - MARGIN)]
        return firsts(ranked)

    @staticmethod
    def by_vibe(cands: list[dict], vibes: list[str]) -> list[dict]:
        """Curated vibe titles taken in turn from each term, so one kind of dish does not fill the list."""
        buckets: dict[tuple, dict] = {}
        for e in cands:
            v = next(v for v in vibes if v in e["vibes"])
            bucket = buckets.setdefault((vibes.index(v), e["vibes"][v]), {})
            held = bucket.get(e["key"])
            if held is None or (held["it"]["price"] is None and e["it"]["price"] is not None):
                bucket[e["key"]] = e
        lists = [list(buckets[k].values()) for k in sorted(buckets)]
        out, seen = [], set()
        while lists and len(out) < MAX_RESULTS:
            for row in lists:
                while row and row[0]["key"] in seen:
                    row.pop(0)
                if row and len(out) < MAX_RESULTS:
                    e = row.pop(0)
                    seen.add(e["key"])
                    out.append(element(e["rid"], e["it"]))
            lists = [row for row in lists if row]
        return out
