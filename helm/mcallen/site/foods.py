"""Food groups and kinds for the home page selector.

One table declares every group, the broad cuisines it stands for and the kinds
listed under it. A place kind is read from a restaurant's cuisine line. A dish
kind holds every restaurant whose menu items, dish line or description name the
dish, by the guide's own search rules, so it counts a dish at any kind of
restaurant. A kind has one membership however many groups list it, so its
number is the same in each. A location a dish put in a kind keeps its proof,
the item or line that names the dish, so the page can show why it is listed.
Standard library only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import catalog

# A kind with fewer restaurants than this is left off the selector lists. It stays
# in the payload, so typing its name still finds it.
MIN_LISTED = 3

# Where a proof was read, strongest first: a checked menu, an earlier sample, the dish line.
PROOF_ORDER = ("menu", "sample", "note")


@dataclass(frozen=True)
class Kind:
    label: str
    cuisine: str = ""  # pattern over the folded cuisine line
    search: tuple[str, ...] = ()  # foods whose restaurants belong, as Guide.serving finds them
    every: tuple[str, ...] = ()  # broad cuisines a member must have, all of them

    @property
    def dish(self) -> bool:
        """Listed as a dish, counted at any restaurant, when only search defines it."""
        return bool(self.search) and not self.cuisine


@dataclass(frozen=True)
class Group:
    id: str
    label: str
    whole: str  # the label of the row that picks the whole group, saying what that row counts
    broad: tuple[str, ...]  # broad cuisines the group stands for. Empty means the union of its dish kinds.
    kinds: tuple[str, ...]


KINDS = {
    "taco-shops": Kind("Taco shops", cuisine=r"taco|taquer"),
    "mexican-seafood": Kind("Mexican seafood", every=("Mexican", "Seafood")),
    "street-food": Kind("Street food and snacks", cuisine=r"antojito|gordita|elote|snack|street", every=("Mexican",)),
    "tex-mex": Kind("Tex-Mex", cuisine=r"tex.?mex"),
    "bakeries-tortillas": Kind("Bakeries and tortillas", cuisine=r"tortill|pan dulce|panader", every=("Mexican",)),
    "tacos": Kind("Tacos", search=("taco",)),
    "fajitas": Kind("Fajitas", search=("fajita",)),
    "enchiladas": Kind("Enchiladas", search=("enchilada",)),
    "birria": Kind("Birria and barbacoa", search=("birria", "barbacoa")),
    "tortas": Kind("Tortas", search=("torta",)),
    "chilaquiles": Kind("Chilaquiles", search=("chilaquiles",)),
    "soups": Kind("Soups and menudo", search=("caldo", "menudo", "pozole")),
    "barbecue": Kind("Barbecue", every=("Barbecue",)),
    "burger-places": Kind("Burger places", cuisine=r"burger"),
    "steakhouses": Kind("Steakhouses", cuisine=r"steak"),
    "sandwich-shops": Kind("Sandwiches and delis", cuisine=r"sandwich|\bdeli\b"),
    "diners": Kind("Diners and home cooking", cuisine=r"diner|country cooking|home-?style|comfort", every=("American",)),
    "burgers": Kind("Burgers", search=("burger",)),
    "wings": Kind("Wings", search=("wings",)),
    "fried-chicken": Kind("Fried chicken", search=("fried chicken",)),
    "brisket": Kind("Brisket", search=("brisket",)),
    "ribs": Kind("Ribs", search=("ribs",)),
    "japanese": Kind("Japanese and sushi", cuisine=r"japanese|sushi|teppanyaki|hibachi|robata|nikkei", search=("sushi",)),
    "korean": Kind("Korean", cuisine=r"korean"),
    "chinese": Kind("Chinese", cuisine=r"chinese"),
    "vietnamese": Kind("Vietnamese", cuisine=r"vietnam"),
    "thai": Kind("Thai", cuisine=r"\bthai\b"),
    "filipino": Kind("Filipino", cuisine=r"filipino"),
    "poke": Kind("Poke", cuisine=r"poke"),
    "dumplings": Kind("Dumplings", search=("dumpling", "potsticker", "gyoza")),
    "ramen": Kind("Ramen", search=("ramen",)),
    "pho": Kind("Pho", search=("pho",)),
    "cajun": Kind("Cajun and boils", cuisine=r"cajun|boil"),
    "shrimp": Kind("Shrimp", search=("shrimp",)),
    "fish": Kind("Fish", search=("fish",)),
    "ceviche": Kind("Ceviche", search=("ceviche",)),
    "crab": Kind("Crab", search=("crab",)),
    "oysters": Kind("Oysters", search=("oyster", "ostiones")),
    "coffee-shops": Kind("Coffee shops", cuisine=r"coffee|espresso"),
    "cafes": Kind("Cafes", cuisine=r"\bcafe"),
    "bakeries": Kind("Bakeries", cuisine=r"bakery|pastr|panader|pan dulce"),
    "boba": Kind("Boba and tea", cuisine=r"boba|\btea\b"),
    "coffee": Kind("Coffee", search=("coffee", "latte")),
    "brunch": Kind("Brunch", cuisine=r"brunch"),
    "breakfast-tacos": Kind("Breakfast tacos", search=("breakfast taco",)),
    "pancakes": Kind("Pancakes and waffles", search=("pancake", "waffle")),
    "pizza-places": Kind("Pizza places", cuisine=r"pizz"),
    "italian-restaurants": Kind("Italian restaurants", cuisine=r"italian"),
    "pizza": Kind("Pizza", search=("pizza",)),
    "pasta": Kind("Pasta", search=("pasta", "spaghetti", "fettuccine", "lasagna")),
    "stir-fried-noodles": Kind("Lo mein and pad thai", search=("lo mein", "chow mein", "pad thai")),
    "food-trucks": Kind("Food trucks and stands", every=("Food trucks and stands",)),
    "latin": Kind("Latin American and Caribbean", every=("Latin American and Caribbean",)),
    "bars": Kind("Bars and brewpubs", every=("Bars and brewpubs",)),
    "vegan": Kind("Vegan and healthy", every=("Vegan and healthy",)),
    "mediterranean": Kind("Middle Eastern and Mediterranean", every=("Middle Eastern and Mediterranean",)),
    "indian": Kind("Indian", every=("Indian",)),
}

GROUPS = (
    Group("mexican", "Mexican", "Any Mexican restaurant", ("Mexican",), (
        "taco-shops", "mexican-seafood", "street-food", "tex-mex", "bakeries-tortillas",
        "tacos", "fajitas", "enchiladas", "birria", "tortas", "chilaquiles", "soups")),
    Group("american", "American", "Any American restaurant", ("American", "Barbecue"), (
        "barbecue", "burger-places", "steakhouses", "sandwich-shops", "diners",
        "burgers", "wings", "fried-chicken", "brisket", "ribs")),
    Group("asian", "Asian", "Any Asian restaurant", ("Asian",), (
        "japanese", "korean", "chinese", "vietnamese", "thai", "filipino", "poke", "dumplings", "ramen", "pho")),
    Group("seafood", "Seafood", "Any seafood restaurant", ("Seafood",), (
        "mexican-seafood", "cajun", "shrimp", "fish", "ceviche", "crab", "oysters")),
    Group("coffee-and-sweets", "Coffee and sweets", "Any cafe or bakery", ("Cafes and bakeries",), (
        "coffee-shops", "cafes", "bakeries", "boba", "coffee")),
    Group("breakfast", "Breakfast", "Any breakfast or brunch place", ("Breakfast and brunch",), (
        "brunch", "breakfast-tacos", "chilaquiles", "pancakes")),
    Group("italian", "Italian", "Any pizza or Italian place", ("Pizza and Italian",), (
        "pizza-places", "italian-restaurants", "pizza", "pasta")),
    Group("noodles", "Noodles", "Any noodle dish", (), ("pasta", "ramen", "stir-fried-noodles", "pho")),
    Group("more", "More", "Any of these", (
        "Latin American and Caribbean", "Middle Eastern and Mediterranean", "Indian", "Vegan and healthy",
        "Food trucks and stands", "Bars and brewpubs", catalog.OTHER), (
        "food-trucks", "latin", "bars", "vegan", "mediterranean", "indian")),
)

# The pick that stands for each broad cuisine, for links that arrive naming one.
FACET_PICK = {
    "Mexican": "mexican",
    "Seafood": "seafood",
    "Barbecue": "barbecue",
    "American": "american",
    "Breakfast and brunch": "breakfast",
    "Cafes and bakeries": "coffee-and-sweets",
    "Pizza and Italian": "italian",
    "Asian": "asian",
    "Middle Eastern and Mediterranean": "mediterranean",
    "Indian": "indian",
    "Latin American and Caribbean": "latin",
    "Vegan and healthy": "vegan",
    "Food trucks and stands": "food-trucks",
    "Bars and brewpubs": "bars",
    catalog.OTHER: "more",
}


def _restaurant(row: dict) -> str:
    """Locations of one brand count as one restaurant, as on the page."""
    return "b:" + row["brand"] if row["brand"] else "i:" + row["id"]


def _served(guide, phrases: tuple[str, ...]) -> dict[str, dict | None]:
    """Locations serving any of these foods, each with the best proof any of them gives."""
    def rank(proof: dict | None) -> int:
        return PROOF_ORDER.index(proof["from"]) if proof else len(PROOF_ORDER)

    best: dict[str, dict | None] = {}
    for phrase in phrases:
        for rid, proof in guide.serving(phrase).items():
            if rid not in best or rank(proof) < rank(best[rid]):
                best[rid] = proof
    return best


def _kind_members(guide, rows: list[dict]) -> tuple[dict[str, set[str]], dict[str, dict[str, dict]]]:
    """Each kind's location ids, and each location's proof for the kinds a dish put it in."""
    members: dict[str, set[str]] = {}
    proofs: dict[str, dict[str, dict]] = {}
    for kid, kind in KINDS.items():
        pattern = re.compile(kind.cuisine) if kind.cuisine else None
        served = _served(guide, kind.search)
        ids = set()
        for row in rows:
            rid = row["id"]
            if not set(kind.every) <= set(row["facets"]):
                continue
            by_cuisine = pattern is not None and pattern.search(catalog.fold(row["cuisine"]))
            if by_cuisine or not (pattern or kind.search):
                ids.add(rid)  # the cuisine line on the card already says why
            elif rid in served:
                ids.add(rid)
                if served[rid]:
                    proofs.setdefault(rid, {})[kid] = served[rid]
        members[kid] = ids
    return members, proofs


def assign(guide, rows: list[dict]) -> tuple[list[dict], dict[str, list[str]], dict[str, dict[str, dict]]]:
    """The selector tree, every location's picks and its proofs, from the /api/guide rows.

    The tree lists each group with its kinds, place kinds first and each sort
    by restaurants, most first. Kinds no restaurant has are dropped. A group's
    dishes flag is true when the group is the union of its dish kinds, so the
    row that picks the whole group belongs with the dishes. The second value
    maps a location id to the ids of the groups and kinds it belongs to. The
    third maps a location id to its proof for each kind a dish put it in, as
    Guide.serving gives it. A location with no such kind is left out.
    """
    restaurant = {row["id"]: _restaurant(row) for row in rows}

    def size(ids: set[str]) -> int:
        return len({restaurant[i] for i in ids})

    kind_members, proofs = _kind_members(guide, rows)
    members = {kid: ids for kid, ids in kind_members.items() if ids}
    tree = []
    for group in GROUPS:
        kinds = sorted((k for k in group.kinds if k in members), key=lambda k: (KINDS[k].dish, -size(members[k])))
        if group.broad:
            ids = {row["id"] for row in rows if set(group.broad) & set(row["facets"])}
        else:
            ids = set().union(*(members[k] for k in kinds))
        members[group.id] = ids
        tree.append({
            "id": group.id,
            "label": group.label,
            "whole": group.whole,
            "dishes": not group.broad,
            "kinds": [{"id": k, "label": KINDS[k].label, "dish": KINDS[k].dish,
                       "listed": size(members[k]) >= MIN_LISTED} for k in kinds],
        })
    picks: dict[str, list[str]] = {row["id"]: [] for row in rows}
    for pick, ids in members.items():
        for rid in ids:
            picks[rid].append(pick)
    return tree, {rid: sorted(found) for rid, found in picks.items()}, proofs
