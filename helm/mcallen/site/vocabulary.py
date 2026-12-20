"""The food search vocabulary, read once from site/vocabulary.json at startup.

The file holds what a diner's words mean to the guide: cuisines, dish kinds and
their groups, cooking methods, food words, moods, weather cues and the
exceptions between them. load() checks it and builds the lookups the other
modules use. Any bad entry raises VocabularyError naming the entry, so the
server stops at startup instead of answering with a half-read vocabulary, and
the tests run the same check on the real file. Standard library only.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import NamedTuple

PATH = Path(__file__).with_name("vocabulary.json")
# A vocabulary this large is a mistake or a different kind of file.
MAX_BYTES = 128 * 1024
# A cuisine, group or pick that stands for the places no cuisine matched. It is not declared in the file.
OTHER = "Other"


class VocabularyError(ValueError):
    """The vocabulary file is unusable. The message names the entry."""


class Vocabulary(NamedTuple):
    """Every lookup built from the file, each in the shape its module used to declare."""
    cuisines: tuple[tuple[str, str], ...]  # (name, pattern) in page order
    kinds: dict[str, dict]  # id -> label, cuisine, search, every
    groups: tuple[dict, ...]  # id, label, whole, broad, kinds
    facet_picks: dict[str, str]
    methods: dict[str, tuple[str, ...]]
    concepts: dict[str, tuple[str, ...]]
    narrower: dict[str, tuple[str, ...]]
    implied_by: dict[str, tuple[str, ...]]
    meatless: frozenset[str]
    modifiers: frozenset[str]
    no_flavor: frozenset[str]
    moods: dict[str, tuple[tuple[str, ...], tuple[str, ...]]]  # id -> (title terms, phrases)
    mood_exclude: dict[str, tuple[str, ...]]
    foods: dict[str, tuple[str, ...]]
    food_exclude: dict[str, tuple[str, ...]]
    cues: dict[str, tuple[str, ...]]
    aliases: dict[str, str]
    chicken_burger: tuple[str, ...]
    sandwich: str
    drinks: tuple[str, ...]
    skip_first: frozenset[str]
    skip_any: frozenset[str]


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKD", value.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _keys(value, where: str, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> dict:
    """An object with exactly these keys, so a misspelled key is an error and not silently ignored."""
    if not isinstance(value, dict):
        raise VocabularyError("%s: expected an object" % where)
    for key in value:
        if key not in required + optional:
            raise VocabularyError("%s: unknown key %r" % (where, key))
    for key in required:
        if key not in value:
            raise VocabularyError("%s: missing key %r" % (where, key))
    return value


def _text(value, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise VocabularyError("%s: expected a non-empty string" % where)
    return value


def _words(value, where: str, *, folded: bool = True) -> tuple[str, ...]:
    """A list of non-empty, distinct strings, folded unless they are labels or ids."""
    if not isinstance(value, list):
        raise VocabularyError("%s: expected a list" % where)
    out = []
    for i, word in enumerate(value):
        item = "%s[%d]" % (where, i)
        _text(word, item)
        if folded and _fold(word) != word:
            raise VocabularyError("%s: %r is not folded (lowercase, no accents)" % (item, word))
        if word in out:
            raise VocabularyError("%s: %r is listed twice" % (item, word))
        out.append(word)
    return tuple(out)


def _pattern(value, where: str) -> str:
    _text(value, where)
    try:
        re.compile(value)
    except re.error as exc:
        raise VocabularyError("%s: invalid pattern: %s" % (where, exc)) from None
    return value


def _section(doc: dict, name: str):
    """The entries of one section, after checking its note."""
    section = _keys(doc.get(name), name, ("note", "entries"))
    _text(section["note"], name + ".note")
    return section["entries"]


def _table(value, where: str, *, folded: bool = True) -> dict[str, tuple[str, ...]]:
    """An object of id -> word list."""
    if not isinstance(value, dict):
        raise VocabularyError("%s: expected an object" % where)
    return {key: _words(words, "%s.%s" % (where, key), folded=folded) for key, words in value.items()}


def _known(value: str, known, where: str, what: str) -> str:
    if value not in known:
        raise VocabularyError("%s: %r is not a known %s" % (where, value, what))
    return value


def _one_meaning(table: dict[str, tuple[str, ...]], where: str) -> None:
    """No word may sit under two ids, since the lookup built from the table keeps only one."""
    owner: dict[str, str] = {}
    for key, words in table.items():
        for word in words:
            if owner.setdefault(word, key) != key:
                raise VocabularyError("%s.%s: %r already means %r" % (where, key, word, owner[word]))


def _no_loop(links: dict[str, tuple[str, ...]], where: str) -> None:
    """Following narrower or implied-by links from any concept never comes back to it."""
    def walk(node: str, path: tuple[str, ...]) -> None:
        for nxt in links.get(node, ()):
            if nxt in path:
                raise VocabularyError("%s.%s: %s loops back" % (where, path[0], " -> ".join(path + (nxt,))))
            walk(nxt, path + (nxt,))

    for start in links:
        walk(start, (start,))


def _cuisines(doc: dict) -> tuple[tuple[str, str], ...]:
    entries = _section(doc, "cuisines")
    if not isinstance(entries, list) or not entries:
        raise VocabularyError("cuisines.entries: expected a list")
    out, seen = [], set()
    for i, entry in enumerate(entries):
        where = "cuisines.entries[%d]" % i
        _keys(entry, where, ("name", "pattern"))
        name = _text(entry["name"], where + ".name")
        if name in seen or name == OTHER:
            raise VocabularyError("%s.name: %r is used twice or reserved" % (where, name))
        seen.add(name)
        out.append((name, _pattern(entry["pattern"], where + ".pattern")))
    return tuple(out)


def _kinds(doc: dict, cuisines: set[str]) -> dict[str, dict]:
    entries = _section(doc, "kinds")
    if not isinstance(entries, dict) or not entries:
        raise VocabularyError("kinds.entries: expected an object")
    out = {}
    for kid, entry in entries.items():
        where = "kinds.entries.%s" % kid
        _keys(entry, where, ("label",), ("cuisine", "search", "every"))
        every = _words(entry.get("every", []), where + ".every", folded=False)
        for i, broad in enumerate(every):
            _known(broad, cuisines, "%s.every[%d]" % (where, i), "cuisine")
        out[kid] = {
            "label": _text(entry["label"], where + ".label"),
            "cuisine": _pattern(entry["cuisine"], where + ".cuisine") if "cuisine" in entry else "",
            "search": _words(entry.get("search", []), where + ".search"),
            "every": every,
        }
    return out


def _groups(doc: dict, kinds: dict, cuisines: set[str]) -> tuple[dict, ...]:
    entries = _section(doc, "groups")
    if not isinstance(entries, list) or not entries:
        raise VocabularyError("groups.entries: expected a list")
    out, seen = [], set()
    for i, entry in enumerate(entries):
        where = "groups.entries[%d]" % i
        _keys(entry, where, ("id", "label", "whole", "broad", "kinds"))
        gid = _text(entry["id"], where + ".id")
        if gid in seen or gid in kinds:
            raise VocabularyError("%s.id: %r is already a group or kind id" % (where, gid))
        seen.add(gid)
        broad = _words(entry["broad"], where + ".broad", folded=False)
        for j, name in enumerate(broad):
            _known(name, cuisines, "%s.broad[%d]" % (where, j), "cuisine")
        members = _words(entry["kinds"], where + ".kinds", folded=False)
        for j, kid in enumerate(members):
            _known(kid, kinds, "%s.kinds[%d]" % (where, j), "kind")
        out.append({"id": gid, "label": _text(entry["label"], where + ".label"),
                    "whole": _text(entry["whole"], where + ".whole"), "broad": broad, "kinds": members})
    return tuple(out)


def _facet_picks(doc: dict, cuisines: set[str], picks: set[str]) -> dict[str, str]:
    entries = _section(doc, "facet_picks")
    if not isinstance(entries, dict):
        raise VocabularyError("facet_picks.entries: expected an object")
    for cuisine, pick in entries.items():
        where = "facet_picks.entries.%s" % cuisine
        _known(cuisine, cuisines, where, "cuisine")
        _known(_text(pick, where), picks, where, "group or kind")
    return dict(entries)


def _moods(doc: dict) -> tuple[dict, dict]:
    entries = _section(doc, "moods")
    if not isinstance(entries, dict) or not entries:
        raise VocabularyError("moods.entries: expected an object")
    moods, exclude = {}, {}
    for mood, entry in entries.items():
        where = "moods.entries.%s" % mood
        _keys(entry, where, ("terms", "phrases"), ("exclude",))
        moods[mood] = (_words(entry["terms"], where + ".terms"), _words(entry["phrases"], where + ".phrases"))
        if "exclude" in entry:
            exclude[mood] = _words(entry["exclude"], where + ".exclude")
    return moods, exclude


def _foods(doc: dict, moods: dict, mood_exclude: dict) -> tuple[dict, dict]:
    entries = _section(doc, "foods")
    if not isinstance(entries, dict) or not entries:
        raise VocabularyError("foods.entries: expected an object")
    foods, exclude = {}, {}
    for food, entry in entries.items():
        where = "foods.entries.%s" % food
        if isinstance(entry, dict) and "mood" in entry:
            _keys(entry, where, ("mood",))
            mood = _known(entry["mood"], moods, where + ".mood", "mood")
            foods[food] = moods[mood][0]
            if mood in mood_exclude:
                exclude[food] = mood_exclude[mood]
            continue
        _keys(entry, where, ("terms",), ("exclude",))
        foods[food] = _words(entry["terms"], where + ".terms")
        if "exclude" in entry:
            exclude[food] = _words(entry["exclude"], where + ".exclude")
    return foods, exclude


def _concepts(doc: dict) -> tuple[dict, dict, dict, frozenset, frozenset, frozenset]:
    concepts = _table(_section(doc, "concepts"), "concepts.entries")
    _one_meaning(concepts, "concepts.entries")
    links = {}
    for name in ("narrower", "implied_by"):
        links[name] = _table(_section(doc, name), name + ".entries")
        for key, targets in links[name].items():
            _known(key, concepts, "%s.entries.%s" % (name, key), "concept")
            for i, target in enumerate(targets):
                _known(target, concepts, "%s.entries.%s[%d]" % (name, key, i), "concept")
        _no_loop(links[name], name + ".entries")
    meatless = frozenset(_words(_section(doc, "meatless"), "meatless.entries"))
    modifiers = frozenset(_words(_section(doc, "modifiers"), "modifiers.entries"))
    no_flavor = frozenset(_words(_section(doc, "no_flavor"), "no_flavor.entries"))
    for i, word in enumerate(sorted(no_flavor)):
        _known(word, concepts, "no_flavor.entries[%d]" % i, "concept")
    return concepts, links["narrower"], links["implied_by"], meatless, modifiers, no_flavor


def _aliases(doc: dict) -> dict[str, str]:
    entries = _section(doc, "aliases")
    if not isinstance(entries, dict):
        raise VocabularyError("aliases.entries: expected an object")
    for key, value in entries.items():
        where = "aliases.entries.%s" % key
        _words([key], where)
        _words([value], where)
    return dict(entries)


def _chicken_burger(doc: dict, concepts: dict) -> tuple[tuple[str, ...], str]:
    entries = _keys(_section(doc, "chicken_burger"), "chicken_burger.entries", ("phrases", "sandwich"))
    phrases = _words(entries["phrases"], "chicken_burger.entries.phrases")
    sandwich = _words([entries["sandwich"]], "chicken_burger.entries.sandwich")[0]
    if sandwich not in {word for words in concepts.values() for word in words}:
        raise VocabularyError("chicken_burger.entries.sandwich: %r is not a concept word" % sandwich)
    return phrases, sandwich


def parse(text: str) -> Vocabulary:
    """Check the file's text and build every lookup, or raise VocabularyError naming the entry."""
    def no_repeat(pairs):
        keys = [k for k, _ in pairs]
        for k in keys:
            if keys.count(k) > 1:
                raise VocabularyError("object lists key %r twice" % k)
        return dict(pairs)

    try:
        doc = json.loads(text, object_pairs_hook=no_repeat)
    except json.JSONDecodeError as exc:
        raise VocabularyError("not valid JSON: %s" % exc) from None
    sections = ("cuisines", "kinds", "groups", "facet_picks", "methods", "concepts", "narrower", "implied_by",
                "meatless", "modifiers", "no_flavor", "moods", "foods", "cues", "aliases", "chicken_burger",
                "drinks", "skip_first", "skip_any")
    _keys(doc, "vocabulary", ("about",) + sections)
    _text(doc["about"], "about")

    cuisines = _cuisines(doc)
    cuisine_names = {name for name, _ in cuisines} | {OTHER}
    kinds = _kinds(doc, cuisine_names)
    groups = _groups(doc, kinds, cuisine_names)
    picks = _facet_picks(doc, cuisine_names, set(kinds) | {g["id"] for g in groups})
    methods = _table(_section(doc, "methods"), "methods.entries")
    _one_meaning(methods, "methods.entries")
    concepts, narrower, implied_by, meatless, modifiers, no_flavor = _concepts(doc)
    moods, mood_exclude = _moods(doc)
    foods, food_exclude = _foods(doc, moods, mood_exclude)
    cues = _table(_section(doc, "cues"), "cues.entries")
    for food in cues:
        _known(food, foods, "cues.entries.%s" % food, "food family")
    chicken_burger, sandwich = _chicken_burger(doc, concepts)
    return Vocabulary(
        cuisines, kinds, groups, picks, methods, concepts, narrower, implied_by, meatless, modifiers, no_flavor,
        moods, mood_exclude, foods, food_exclude, cues, _aliases(doc), chicken_burger, sandwich,
        _words(_section(doc, "drinks"), "drinks.entries"),
        frozenset(_words(_section(doc, "skip_first"), "skip_first.entries")),
        frozenset(_words(_section(doc, "skip_any"), "skip_any.entries")),
    )


def load(path: Path = PATH) -> Vocabulary:
    """Read and check the vocabulary file."""
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise VocabularyError("%s is %d bytes, over the %d byte limit" % (path.name, size, MAX_BYTES))
    try:
        return parse(path.read_text(encoding="utf-8"))
    except VocabularyError as exc:
        raise VocabularyError("%s: %s" % (path.name, exc)) from None


VOCABULARY = load()
