"use strict";
// List logic for the Valley Table home page, with no DOM: which locations fit the reader's picks, how
// many restaurants a further choice would show, and which food kinds match typed text. The page loads
// this file before app.js. The tests load it in Node.
//
// picks is { food: Set of group and kind ids, price: Set of tier indexes, menus: boolean }. The page's
// picks also hold q, the typed search, and mood, the id of a chosen mood or "".
// A location is { key, kinds, tier, checked }. Locations of one brand share a key and count once.
(function (api) {
  if (typeof module === "object" && module.exports) module.exports = api;
  else globalThis.ValleyList = api;
})((function () {
  // One test per facet. Several picks inside one facet widen it, so food picks are a union.
  const PASSES = {
    food: (it, picks) => picks.food.size === 0 || it.kinds.some((kind) => picks.food.has(kind)),
    price: (it, picks) => picks.price.size === 0 || picks.price.has(it.tier),
    menus: (it, picks) => !picks.menus || it.checked,
  };
  const HAS = {
    food: (it, id) => it.kinds.includes(id),
    price: (it, tier) => it.tier === tier,
    menus: (it) => it.checked,
  };
  const FACETS = Object.keys(PASSES);

  // True when a location passes every facet, or every facet except the one named.
  function fits(it, picks, except) {
    return FACETS.every((facet) => facet === except || PASSES[facet](it, picks));
  }

  function restaurants(locations) {
    return new Set(locations.map((it) => it.key)).size;
  }

  function matching(pool, picks) {
    return pool.filter((it) => fits(it, picks));
  }

  // A place can have a checked menu without the search naming a dish on it.
  // With an older search response, require a matching checked item as before.
  const isChecked = (m) => Boolean(m.anchor);
  const checkedHit = (found, id) => Boolean(found?.matches.get(id)?.items.some(isChecked));

  function searchPool(records, found) {
    return records.filter((it) => !found || found.ids.has(it.id)).map((it) => ({
      it, key: it.key, kinds: it.kinds, tier: it.tier,
      checked: !found || found.places?.has(it.id) ? it.menus > 0 : checkedHit(found, it.id),
    }));
  }

  function searchRank(found, id) {
    if (found?.exact?.has(id)) return 0;
    return checkedHit(found, id) ? 1 : 2;
  }

  // Similar dishes are already checked. Apply the current picks to the restaurant,
  // including its meal estimate, each time a cached answer is displayed.
  function similarMatches(dishes, picks) {
    return dishes.filter(({ it }) => fits({ ...it, checked: true }, picks));
  }

  // Restaurants one choice in a facet shows, given the picks in every other facet. The facet's own
  // picks are left out, so the number beside a choice is the list that choice alone would give.
  function countChoice(pool, picks, facet, value) {
    return restaurants(pool.filter((it) => fits(it, picks, facet) && HAS[facet](it, value)));
  }

  // A mood is a list of its own, apart from every other pick, and choosing one clears the rest. A
  // search or a pick beside a mood was therefore made after it, and the mood gives way.
  function moodKept(picks) {
    return picks.q || picks.food.size || picks.price.size || picks.menus ? "" : picks.mood;
  }

  // Tier index from the unrounded price: 0 below the first limit, up to limits.length at or above
  // the last. A place with no price has no tier.
  function tierOf(price, limits) {
    if (price === null) return null;
    const i = limits.findIndex((limit) => price < limit);
    return i === -1 ? limits.length : i;
  }

  // One entry per tier: its dollar signs, a short range for a small tile and the range in words.
  function tiers(limits) {
    return [...limits, null].map((limit, i) => {
      const from = limits[i - 1];
      if (i === 0) return { signs: "$", range: `under $${limit}`, long: `under $${limit}` };
      if (limit === null) return { signs: "$".repeat(i + 1), range: `$${from} up`, long: `$${from} and up` };
      return { signs: "$".repeat(i + 1), range: `$${from}–${limit}`, long: `$${from} to $${limit}` };
    });
  }

  const fold = (text) => text.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
  const wordsOf = (text) => fold(text).split(/[^a-z0-9]+/).filter(Boolean);

  // Offer a control before treating dollar amounts as street numbers. Only
  // suggest a budget the guide can express exactly with its meal price tiers.
  function searchHint(text, limits, moods) {
    const q = text.trim().replace(/\s+/g, " ");
    const amount = /(?:^| )(?:under )?\$ *(\d+(?:\.\d+)?)$/i.exec(q);
    const signs = /(?:^| )(\$+)$/.exec(q);
    if (amount || signs) {
      const price = [];
      if (amount) {
        const end = limits.indexOf(Number(amount[1]));
        for (let i = 0; i <= end; i++) price.push(i);
      } else if (signs[1].length <= limits.length + 1) {
        price.push(signs[1].length - 1);
      }
      return { q: q.slice(0, (amount || signs).index), price };
    }
    const mood = Object.keys(moods).find((id) => fold(moods[id]) === fold(q));
    if (mood) return { mood };
    const city = /\bnear me\b/i.test(q);
    const hours = /\bopen now\b/i.test(q);
    if (city || hours) {
      return { q: q.replace(/\b(?:near me|open now)\b/gi, "").trim().replace(/ +/g, " "), city, hours };
    }
    return null;
  }

  // Groups and kinds whose label has a word starting with each typed word. A label that starts with
  // the text comes first, then tree order. A kind listed by several groups appears once, with them all.
  function suggest(tree, text) {
    const typed = wordsOf(text);
    if (!typed.length) return [];
    const rank = (label) => {
      const words = wordsOf(label);
      if (!typed.every((t) => words.some((w) => w.startsWith(t)))) return -1;
      return fold(label).startsWith(fold(text).trim()) ? 0 : 1;
    };
    const hits = new Map();
    for (const group of tree) {
      const own = rank(group.label);
      if (own >= 0) hits.set(group.id, { id: group.id, label: group.label, groups: [], rank: own });
      for (const kind of group.kinds) {
        const r = rank(kind.label);
        if (r < 0) continue;
        const hit = hits.get(kind.id) || { id: kind.id, label: kind.label, groups: [], rank: r };
        hit.groups.push(group.label);
        hits.set(kind.id, hit);
      }
    }
    return [...hits.values()].sort((a, b) => a.rank - b.rank).map(({ id, label, groups }) => ({ id, label, groups }));
  }

  return {
    fits, restaurants, matching, countChoice, moodKept, tierOf, tiers, suggest,
    isChecked, checkedHit, searchPool, searchRank, similarMatches, searchHint,
  };
})());
