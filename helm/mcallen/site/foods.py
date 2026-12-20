"""Food groups and kinds for the home page selector.

The vocabulary file declares every group, the broad cuisines it stands for and
the kinds listed under it. A place kind is read from a restaurant's cuisine line. A dish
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
import vocabulary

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


KINDS = {kid: Kind(**fields) for kid, fields in vocabulary.VOCABULARY.kinds.items()}
GROUPS = tuple(Group(**fields) for fields in vocabulary.VOCABULARY.groups)
FACET_PICK = vocabulary.VOCABULARY.facet_picks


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
