"use strict";
// Valley Table home page. Every string from the server reaches the page through
// textContent or setAttribute. Place links are /place/ID, built with encodeURIComponent.
// The list rules and every count come from /list.js, which loads first.
(() => {
  const {
    districts, districtFor, pointFor, positionError, milesBetween, byDistance,
    restaurants, matching, countChoice, moodKept, tierOf, tiers, suggest,
    isChecked, checkedHit, searchPool, searchRank, similarMatches, searchHint, withoutLocationHint,
  } = globalThis.ValleyList;
  const PAGE = { phone: 10, wide: 20 }; // rows added per step of the list
  const MAX_Q = 120;
  const SEARCH_CACHE = 40;
  const DEBOUNCE = 200;
  const SUGGESTIONS = 5; // most food kinds offered under the search box
  const SVG = "http://www.w3.org/2000/svg";
  const WIDE = window.matchMedia("(min-width: 1100px)");
  const PICK_ID = /^[a-z0-9-]{1,40}$/;
  const NOTES = {
    indirect: ["quiet", "Not recently confirmed"],
    unknown: ["warn", "Unconfirmed, call first"],
  };
  const METHODS = new Set(["fried", "grilled", "smoked", "baked", "roasted", "steamed", "boiled", "raw"]);
  const CHANNEL = {
    restaurant: "Restaurant menu",
    pickup: "Pickup menu",
    delivery: "Delivery app",
    listing: "Public listing",
  };
  const ANCHOR = /^dish-[0-9a-f]{16}$/;
  // Where the dish that put a restaurant in a picked food was read, strongest first.
  const PROOF = { menu: "On the menu", sample: "In an earlier sample", note: "In the guide's notes" };
  const PROOFS = 3; // most dishes one card shows for the picked foods
  const PICKS = 12; // most dishes a mood or a similar-dishes answer shows
  const VIBES = { comfort: "Comfort food", share: "For sharing", sweet: "Sweet tooth", date: "Date night", brunch: "Brunch" };
  const FALLBACK_MOODS = ["comfort", "share", "sweet"]; // offered when similar dishes come back empty
  const SORT_LABEL = { browse: "Most details first", query: "Menu matches first", exact: "Exact names first" };
  const AREAS = new Map([["", "All areas"], ...districts.map(({ id, name, city }) =>
    [id, name.endsWith(city) ? name : `${name}, ${city}`])]);

  const $ = (id) => document.getElementById(id);
  const ui = {
    intro: $("intro"), summary: $("summary"), form: $("search"), q: $("q"), qClear: $("q-clear"), suggest: $("suggest"),
    locate: $("around-here"), radius: $("radius"), nearbyClear: $("nearby-clear"), nearbyStatus: $("nearby-status"),
    nearbyCount: $("nearby-count"), locationPrompt: $("location-prompt"),
    start: $("start"), startShow: $("start-show"), browse: $("browse"), side: $("side"),
    chips: $("chips"), chipPrice: $("chip-price-text"), chipMenus: $("chip-menus"), moodBar: $("mood-bar"),
    section: $("results-section"), count: $("list-title"), sub: $("list-sub"), tools: $("list-tools"),
    position: $("position"), sort: $("sort"), listHead: $("list-head"), list: $("list"),
    notice: $("notice"), noticeText: $("notice-text"), noticeAction: $("notice-action"), help: $("search-help"),
    paging: $("paging"), shown: $("shown"), more: $("more"), narrowOpen: $("narrow-open"),
    widen: $("widen"), widenList: $("widen-list"),
    similar: $("similar"), similarTitle: $("similar-title"), similarText: $("similar-text"), similarAsk: $("similar-ask"),
    similarNote: $("similar-note"), similarMoods: $("similar-moods"), similarList: $("similar-list"), keyPrice: $("key-price"),
    food: $("food"), foodPills: $("food-pills"), foodQ: $("food-q"), foodContext: $("food-context"), foodSplit: $("food-split"),
    foodGroups: $("food-groups"), foodKinds: $("food-kinds"), foodHits: $("food-hits"), foodShow: $("food-show"),
    narrow: $("narrow"), narrowBody: $("narrow-body"), narrowShow: $("narrow-show"),
  };

  // ---- state ---------------------------------------------------------------

  let guide = null; // the loaded guide: records, the food tree and the price tiers
  // The reader's picks. food holds group and kind ids, price holds tier indexes.
  const state = { q: "", district: "", food: new Set(), price: new Set(), menus: false, sort: "", mood: "", nearby: null };
  let locating = null; // only the current one-time location request may update the list
  let view = "start"; // "start" shows the picks and no list, "list" shows the list
  let pool = []; // locations the picks choose from: the whole guide, or the current search's matches
  let shown = PAGE.phone;
  let openKeys = new Set(); // branch lists the reader has expanded
  let restore = null; // scroll and focus to apply after the first settled render
  let beforeNarrow = null; // picks and position to restore if the sheet is dismissed
  let timer = 0; // pending search-box filter
  const searches = new Map(); // query -> { ids, places, exact, matches }
  let inflight = null; // { q, ctrl }
  let failed = ""; // query whose last request failed
  const foodView = { group: "", typed: "" }; // what the food selector shows
  const asked = new Map(); // "mood:ID" or "similar:QUERY" -> { status, picks } or { failed: true }
  let asking = null; // { key, ctrl } for the one dishes request that may render

  // ---- helpers -------------------------------------------------------------

  const str = (v) => (typeof v === "string" ? v.trim() : "");
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const day = (v) => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : "");
  const methods = (v) => (Array.isArray(v) ? [...new Set(v.filter((m) => METHODS.has(m)))] : []);
  const channel = (v) => (Object.hasOwn(CHANNEL, v) ? v : null);
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const int = (n) => n.toLocaleString("en-US");
  const plural = (n, word) => `${int(n)} ${word}${n === 1 ? "" : "s"}`;
  const dishes = (n) => `${int(n)} ${n === 1 ? "dish" : "dishes"}`;
  const money = (v) => "$" + v.toFixed(2); // a single item keeps its cents
  const dollars = (v) => "$" + int(Math.round(v));
  const placeUrl = (id) => "/place/" + encodeURIComponent(id);
  const byText = (a, b) => a.localeCompare(b, "en", { sensitivity: "base" });
  const page = () => (WIDE.matches ? PAGE.wide : PAGE.phone);
  const either = (words) => (words.length > 1 ? `${words.slice(0, -1).join(", ")} or ${words[words.length - 1]}` : words.join(""));
  const both = (words) => (words.length > 1 ? `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}` : words.join(""));

  function toggle(set, value) {
    if (!set.delete(value)) set.add(value);
  }

  // The same test the place page applies: a plain https link with a host and no credentials.
  function safeSource(v) {
    if (typeof v !== "string" || !v || v.length > 2048 || /[\s\\\x00-\x1f\x7f]/.test(v)) return null;
    const authority = /^https:\/\/([^/?#]*)/i.exec(v);
    if (!authority || authority[1].includes("@")) return null;
    try {
      const u = new URL(v);
      return u.protocol === "https:" && u.hostname && !u.username && !u.password ? u : null;
    } catch {
      return null;
    }
  }

  // One menu item from the server, kept only as data. An earlier sample keeps no source. Any other
  // item counts as checked only with a valid anchor and a safe source, the two things its row on the
  // place page needs. Without them it is dropped, so it never links out or passes a checked filter.
  function readItem(m) {
    if (!m || !str(m.dish)) return null;
    const sample = m.kind === "sample";
    const src = !sample && m.kind === "menu" && typeof m.anchor === "string" && ANCHOR.test(m.anchor)
      ? safeSource(m.source) : null;
    if (!sample && !src) return null;
    return {
      dish: str(m.dish),
      price: num(m.price) !== null && m.price >= 0 ? m.price : null,
      methods: methods(m.methods),
      channel: channel(m.channel),
      sample,
      checked: sample ? "" : day(m.checked),
      source: src ? src.href : "",
      host: src ? src.hostname.replace(/^www\./, "") : "",
      anchor: src ? m.anchor : "",
    };
  }

  // What names each dish kind at one location, by kind id: a checked item with its row on the place
  // page, an earlier sample, or the guide's own dish line. Anything else is dropped.
  function readProof(raw, dishLine) {
    const out = new Map();
    for (const [kind, p] of Object.entries(raw && typeof raw === "object" ? raw : {})) {
      if (!PICK_ID.test(kind) || !p || !Object.hasOwn(PROOF, p.from)) continue;
      const anchor = p.from === "menu" && typeof p.anchor === "string" && ANCHOR.test(p.anchor) ? p.anchor : "";
      const dish = p.from === "note" ? dishLine : str(p.dish);
      if (!dish || (p.from === "menu" && !anchor)) continue;
      out.set(kind, { from: p.from, dish, price: p.from !== "note" && num(p.price) !== null && p.price >= 0 ? p.price : null, anchor });
    }
    return out;
  }

  function fmtDate(d) {
    const [y, m, dd] = d.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, dd)).toLocaleDateString("en-US", {
      month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
    });
  }

  function el(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    }
    node.append(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false && k !== ""));
    return node;
  }

  function svg(tag, attrs, ...kids) {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    node.append(...kids);
    return node;
  }

  const icon = (name, box, d, width) => svg("svg", { class: name, "aria-hidden": "true", viewBox: box, focusable: "false" },
    svg("path", { d, fill: "none", stroke: "currentColor", "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round" }));
  const chevron = () => icon("chevron", "0 0 12 8", "M1 1l5 5 5-5", "2");
  const cross = () => icon("x", "0 0 10 10", "M2 2l6 6M8 2l-6 6", "1.5");
  const check = () => icon("tick", "0 0 12 10", "M1 5.5l3.5 3.5L11 1.5", "2");
  const arrow = () => icon("go", "0 0 8 12", "M1.5 1l5 5-5 5", "2");

  // ---- data ----------------------------------------------------------------

  function normalize(r, index, limits) {
    const price = num(r.price);
    const it = {
      index,
      id: typeof r.id === "string" ? r.id : "",
      name: str(r.name) || "Unnamed place",
      brand: str(r.brand),
      street: str(r.street),
      city: str(r.city),
      district: districtFor(r),
      point: pointFor(r),
      cuisine: str(r.cuisine),
      proof: readProof(r.proof, str(r.food)),
      price: price !== null && price >= 0 ? price : null,
      activity: Object.hasOwn(NOTES, r.activity) ? r.activity : r.activity === "recent" ? "recent" : "unknown",
      kinds: Array.isArray(r.kinds) ? r.kinds.filter((k) => typeof k === "string" && PICK_ID.test(k)) : [],
      listed: str(r.listed),
      menus: Number.isInteger(r.menuCount) && r.menuCount > 0 ? r.menuCount : 0,
    };
    it.tier = tierOf(it.price, limits);
    it.key = it.brand ? "b:" + it.brand : "i:" + it.id;
    return it;
  }

  // The food tree as the server sends it: groups in order, each with the label of its whole-group
  // row and its kinds. Anything malformed is dropped.
  function readTree(raw) {
    const text = (v) => (typeof v === "string" && v.trim() ? v.trim() : "");
    const id = (v) => (typeof v === "string" && PICK_ID.test(v) ? v : "");
    return (Array.isArray(raw) ? raw : [])
      .filter((g) => g && id(g.id) && text(g.label) && Array.isArray(g.kinds))
      .map((g) => ({
        id: g.id,
        label: text(g.label),
        whole: text(g.whole) || text(g.label),
        dishes: g.dishes === true,
        kinds: g.kinds.filter((k) => k && id(k.id) && text(k.label))
          .map((k) => ({ id: k.id, label: text(k.label), dish: k.dish === true, listed: k.listed === true })),
      }));
  }

  function load(data) {
    if (!data || !Array.isArray(data.restaurants)) throw new Error("bad guide");
    const limits = Array.isArray(data.limits) ? data.limits : [];
    if (!limits.length || !limits.every((n, i) => num(n) !== null && n > (i ? limits[i - 1] : 0))) throw new Error("bad limits");
    const seen = new Set();
    const records = data.restaurants
      .filter((r) => r && typeof r === "object")
      .map((r, i) => normalize(r, i, limits))
      .filter((it) => it.id && !seen.has(it.id) && seen.add(it.id));
    const byKey = new Map();
    for (const it of records) byKey.set(it.key, [...(byKey.get(it.key) || []), it]);
    const tree = readTree(data.food);
    const labels = new Map(); // pick id -> label
    const parents = new Map(); // kind id -> labels of the groups that list it
    const proves = new Map(); // pick id -> the kinds whose proof says why a restaurant is under that pick
    for (const g of tree) {
      labels.set(g.id, g.label);
      proves.set(g.id, g.dishes ? g.kinds.map((k) => k.id) : []);
      for (const k of g.kinds) {
        labels.set(k.id, k.label);
        parents.set(k.id, [...(parents.get(k.id) || []), g.label]);
        proves.set(k.id, [k.id]);
      }
    }
    return {
      records,
      byKey,
      byId: new Map(records.map((it) => [it.id, it])),
      menus: records.some((it) => it.menus > 0),
      live: data.explore === true, // similar dishes may send a phrase to the embedding service
      typesafe: data.explore === true && data.typesafe === true,
      updated: day(data.updated),
      limits,
      tiers: tiers(limits),
      tree,
      labels,
      parents,
      proves,
    };
  }

  // ---- URL -----------------------------------------------------------------

  // The picks and the view an address asks for. Any query string means the list.
  function parseUrl() {
    const p = new URLSearchParams(location.search);
    const ids = (name) => (p.get(name) || "").split(",").filter(Boolean);
    const tierCount = guide.tiers.length;
    const picks = {
      q: (p.get("q") || "").trim().slice(0, MAX_Q),
      district: AREAS.has(p.get("district")) ? p.get("district") : "",
      food: new Set(ids("food").filter((id) => guide.labels.has(id))),
      price: new Set(ids("price").map(Number).filter((n) => Number.isInteger(n) && n >= 1 && n <= tierCount).map((n) => n - 1)),
      menus: guide.menus && p.get("menus") === "1",
      sort: ["price", "name"].includes(p.get("sort")) ? p.get("sort") : "",
      mood: Object.hasOwn(VIBES, p.get("mood")) ? p.get("mood") : "",
    };
    // A mood can share its address with a district. Other picks take precedence over it.
    picks.mood = moodKept(picks);
    return { view: location.search.length > 1 ? "list" : "start", picks };
  }

  // The start page keeps its picks out of the address. The list always has a query string, so a
  // reload or a shared link opens the list again.
  function urlFor(s, v) {
    if (v === "start") return "/";
    const parts = s.mood ? ["mood=" + s.mood] : [
      s.q && "q=" + encodeURIComponent(s.q),
      s.food.size && "food=" + [...s.food].join(","),
      s.price.size && "price=" + [...s.price].sort().map((t) => t + 1).join(","),
      s.menus && "menus=1",
      s.sort && "sort=" + s.sort,
    ].filter(Boolean);
    if (s.district) parts.push("district=" + s.district);
    return "/?" + (parts.join("&") || "show=all");
  }

  // Entering the list from the start page adds one history entry, so Back returns to the start
  // page. Every later change replaces the entry.
  function writeUrl(enter) {
    const url = urlFor(state, view) + location.hash;
    if (url === location.pathname + location.search + location.hash) return;
    if (enter) history.pushState(null, "", url);
    else history.replaceState(null, "", url);
  }

  function saveView(focus) {
    // Even scroll, focus and open branches can reflect a nearby result. Keep them out of history.
    const saved = state.nearby ? {} : { shown, open: [...openKeys], scroll: window.scrollY, focus: focus || null };
    // Back from a related dish needs the original guide-wide answer, never the locally filtered
    // subset. Save only public item data. Never repeat an opt-in request.
    const answer = focus?.similar && asked.get(similarKey());
    if (answer?.picks) {
      saved.related = {
        q: state.q, status: answer.status, direct: answer.direct,
        items: answer.picks.map(({ it, m }) => ({ id: it.id, item: { ...m, kind: "menu" } })),
      };
    }
    if (!state.nearby || saved.related) history.replaceState(saved, "", location.href);
  }

  function restoreView() {
    if (!restore || ui.list.inert || (failed && failed === state.q)) return;
    const { scroll, focus } = restore;
    restore = null;
    if (typeof scroll === "number") window.scrollTo({ top: scroll, behavior: "instant" });
    else if (location.hash.length > 1) document.querySelector(":target")?.scrollIntoView();
    if (!focus) return;
    const list = focus.similar ? ui.similarList : ui.list;
    const link = [...list.querySelectorAll("a[data-id]")].find((a) =>
      typeof focus === "string" ? a.dataset.id === focus :
        a.getAttribute("href") === focus.href && a.classList.contains("branch-link") === focus.branch);
    if (link) {
      link.focus({ preventScroll: true });
      const rect = link.getBoundingClientRect();
      if (rect.bottom < 0 || rect.top > innerHeight) link.scrollIntoView({ block: "center" });
    }
  }

  const picked = () => Boolean(state.nearby || state.district || state.food.size || state.price.size || state.menus);

  // ---- one-time location ---------------------------------------------------

  const locationHint = ui.nearbyStatus.textContent;

  function syncNearby(message) {
    const { nearby } = state;
    const nearest = ui.sort.querySelector('[value="nearest"]');
    nearest.disabled = nearest.hidden = !nearby;
    ui.radius.hidden = !nearby;
    ui.radius.value = String(nearby?.radius ?? 5);
    ui.locate.setAttribute("aria-disabled", String(Boolean(locating)));
    ui.locate.classList.toggle("chip-button", !nearby);
    ui.locate.classList.toggle("text-button", Boolean(nearby));
    $("nearby-label").textContent = nearby ? "Refresh location" : "Around here";
    if (!nearby) ui.nearbyCount.replaceChildren();
    ui.nearbyClear.textContent = locating ? "Cancel" : "Turn off";
    if (!nearby && !locating && document.activeElement === ui.nearbyClear) ui.locate.focus();
    ui.nearbyClear.hidden = !nearby && !locating;
    ui.nearbyStatus.textContent = nearby
      ? `Approx. straight-line miles · ${nearby.miles.size} of ${guide.records.length} locations covered.`
      : message || locationHint;
  }

  // Use the settled list's brand count. Searches in progress, errors and hints have no count yet.
  function showNearbyCount(n) {
    if (!state.nearby) return;
    if (timer || n === undefined) return ui.nearbyCount.replaceChildren();
    const count = plural(n, "restaurant");
    const range = ` within ${plural(state.nearby.radius, "mile")}`;
    if (ui.nearbyCount.textContent !== count + range) {
      ui.nearbyCount.replaceChildren(count, el("span", { class: "vh" }, range));
    }
  }

  function forgetNearby() {
    clearTimeout(locating?.timer);
    locating = null;
    state.nearby = null;
    // A pending text search can otherwise leave old distances visible until the reply arrives.
    ui.list.replaceChildren();
    ui.similarList.replaceChildren();
    syncNearby();
  }

  function requestLocation() {
    const radius = state.nearby?.radius ?? 5;
    if (state.nearby) {
      forgetNearby();
      changed();
    }
    const job = {};
    locating = job;
    syncNearby("Checking your location once…");
    const finish = (position, error) => {
      // getCurrentPosition has no abort. Discard cancelled, superseded and late responses.
      if (locating !== job) return;
      locating = null;
      clearTimeout(job.timer);
      const reason = error || positionError(position, Date.now());
      if (reason) return syncNearby(reason + " Try again or pick a district.");
      const miles = new Map();
      for (const it of guide.records) {
        if (it.point) miles.set(it.id, milesBetween(position.coords, it.point));
      }
      state.nearby = { miles, radius, nearest: true };
      ui.list.replaceChildren();
      syncNearby();
      changed(true);
      // Don't take focus back from someone who moved on while the browser was checking.
      if (document.activeElement === ui.locate || document.activeElement === ui.nearbyClear) {
        ui.radius.focus({ preventScroll: true });
      }
    };
    const fail = (error) => finish(null, error?.code === 1
      ? "Location access was denied. Set Location to Ask for this site (iPhone Safari → Page Menu → Website Settings)."
      : error?.code === 3 ? "The location check timed out." : "Location is unavailable.");
    // Browser timeouts may exclude time waiting for permission.
    job.timer = setTimeout(() => fail({ code: 3 }), 15000);
    try {
      navigator.geolocation.getCurrentPosition(finish, fail, { maximumAge: 0, timeout: 10000 });
    } catch {
      fail();
    }
  }

  // ---- search --------------------------------------------------------------

  function readSearch(data) {
    if (!data || !Array.isArray(data.ids)) throw new Error("bad search reply");
    const ids = new Set(data.ids.filter((id) => typeof id === "string"));
    const subset = (list) => new Set(Array.isArray(list) ? list.filter((id) => ids.has(id)) : []);
    const places = subset(data.places);
    const exact = subset(data.exact);
    const matches = new Map();
    const raw = data.matches && typeof data.matches === "object" ? data.matches : {};
    for (const [id, hit] of Object.entries(raw)) {
      if (!hit || !Array.isArray(hit.items)) continue;
      const items = hit.items.map(readItem).filter(Boolean);
      const count = Number.isInteger(hit.count) && hit.count >= items.length ? hit.count : items.length;
      if (items.length) matches.set(id, { count, items });
    }
    return { ids, places, exact, matches };
  }

  function search(q) {
    if (inflight && inflight.q === q) return;
    if (inflight) inflight.ctrl.abort();
    const job = { q, ctrl: new AbortController() };
    inflight = job;
    fetch("/api/search?q=" + encodeURIComponent(q), { headers: { Accept: "application/json" }, signal: job.ctrl.signal })
      .then((res) => {
        if (!res.ok) throw new Error(String(res.status));
        return res.json();
      })
      .then((data) => {
        if (searches.size >= SEARCH_CACHE) searches.delete(searches.keys().next().value);
        searches.set(q, readSearch(data));
      })
      .catch(() => {
        if (!job.ctrl.signal.aborted) failed = q;
      })
      .finally(() => {
        // A newer query or a clear replaces this job. Only the current one renders,
        // and not while a typed query is still waiting on the debounce: changed() renders that.
        if (inflight !== job) return;
        inflight = null;
        if (!job.ctrl.signal.aborted && !timer && state.q === q) render();
      });
  }

  function cancelSearch() {
    if (inflight) inflight.ctrl.abort();
    inflight = null;
  }

  // ---- picks, counts and groups --------------------------------------------

  const poolFor = (found) => searchPool(guide.records, found);

  const total = (picks) => restaurants(matching(pool, picks || state));
  const foodText = () => (state.food.size ? either([...state.food].map((id) => guide.labels.get(id))) : "Any food");
  const priceText = () => (state.price.size ? either([...state.price].sort().map((t) => guide.tiers[t].signs)) : "Any price");

  // The other picks in words, for the line that says what each number counts.
  function others(except) {
    return [
      state.q && view === "list" && `matching “${state.q}”`,
      except !== "food" && state.food.size && `for ${foodText()}`,
      except !== "price" && state.price.size && `at ${priceText()}`,
      except !== "menus" && state.menus && "with a checked menu",
      except !== "district" && state.district && `in ${AREAS.get(state.district)}`,
      state.nearby && `within ${plural(state.nearby.radius, "mile")}`,
    ].filter(Boolean).join(" ");
  }

  const SORTS = {
    price: (a, b) => (a.price === null) - (b.price === null) || (a.price || 0) - (b.price || 0) || a.index - b.index,
    name: (a, b) => byText(a.brand || a.name, b.brand || b.name) || a.index - b.index,
  };

  // Under default ordering, exact names lead, then matching checked items.
  // Keep the guide's order within each group and when browsing.
  function matchingGroups(found) {
    const rank = (a, b) => searchRank(found, a.id) - searchRank(found, b.id);
    const order = SORTS[state.sort] || rank;
    const list = matching(pool, state).map((p) => p.it);
    if (!state.nearby) return group(list.sort(order));
    const closest = (a, b) => byDistance(state.nearby, a, b) || rank(a, b);
    // The explicit search order and its match counts consider every eligible branch.
    // Keep the best match's rank while displaying the closest address first within the chain.
    if (!state.nearby.nearest && !state.sort) return group(list.sort(rank)).map((members) => members.sort(closest));
    // Price and name sorts compare the displayed branches.
    const groups = group(list.sort(closest));
    return state.nearby.nearest ? groups : groups.sort(([a], [b]) => order(a, b) || a.index - b.index);
  }

  // Sorted locations into groups by key in first-appearance order, so a group sits where its best branch does.
  function group(list) {
    const out = new Map();
    for (const it of list) {
      const g = out.get(it.key);
      if (g) g.push(it);
      else out.set(it.key, [it]);
    }
    return [...out.values()];
  }

  // ---- rows ----------------------------------------------------------------

  function note(it, extra) {
    const n = NOTES[it.activity];
    return n ? el("span", { class: `note ${n[0]} ${extra || ""}`.trim() }, n[1]) : null;
  }

  // The tier as dollar signs, with the unused ones dimmed, and its words for a screen reader.
  function signs(it) {
    if (it.tier === null) return null;
    const tier = guide.tiers[it.tier];
    return el("span", { class: "signs" },
      el("span", { class: "vh" }, `Price ${tier.long}, `),
      el("span", { "aria-hidden": "true" }, tier.signs),
      el("span", { class: "signs-off", "aria-hidden": "true" }, "$".repeat(guide.tiers.length - it.tier - 1)));
  }

  const about = (it) => (it.price !== null ? el("span", { class: "about" }, "about " + dollars(it.price)) : null);
  const muted = (text) => el("span", { class: "muted" }, text);
  const cut = (text) => el("span", { class: "cut" }, text);

  function distance(it) {
    const miles = state.nearby?.miles.get(it.id);
    if (miles === undefined) return null;
    const label = miles < 0.1 ? "<0.1 mi" : `${miles.toFixed(1)} mi`;
    return el("span", { class: "distance" }, label, it.point.status === "approximate" && " · estimated site");
  }

  function listedCard(listed) {
    if (listed === "not listed" || !listed) return muted("not listed");
    if (listed === "unclear") return cut("Unclear, see page");
    if (listed === "Closed") return cut("Listed closed today");
    return cut("Listed today " + listed);
  }

  function listedCell(listed) {
    if (listed === "not listed" || !listed) return muted("not listed");
    return el("span", null, listed);
  }

  function card(it, name, count) {
    return el("a", { class: "card", href: placeUrl(it.id), "data-id": it.id },
      el("div", { class: "card-top" },
        el("span", { class: "city" }, count > 1 ? `${it.city} · ${int(count)} locations` : it.city), note(it)),
      el("div", { class: "card-main" }, el("span", { class: "card-name" }, name), signs(it)),
      el("div", { class: "card-sub" }, el("span", { class: "cuisine" }, it.cuisine), about(it)),
      el("div", { class: "facts" },
        state.nearby && [el("span", { class: "fact-label" }, "Away"), distance(it)],
        el("span", { class: "fact-label" }, "Hours"), listedCard(it.listed),
        el("span", { class: "fact-label" }, "Street"), cut(it.street)));
  }

  function tableRow(it, name) {
    return el("a", { class: "trow", href: placeUrl(it.id), "data-id": it.id },
      el("div", { class: "col-place" },
        el("div", { class: "card-name" }, name),
        el("div", { class: "cuisine" }, it.cuisine)),
      el("div", { class: "col-where" },
        el("span", { class: "where-city" }, it.city),
        distance(it),
        el("span", { class: "where-street" }, it.street),
        note(it, "where-note")),
      el("div", { class: "col-listed" }, listedCell(it.listed)),
      el("div", { class: "col-price" }, signs(it), about(it)));
  }

  // A small link to the checked menus on a place page, outside every other link.
  const menuLink = (it) => it.menus > 0 &&
    el("a", { class: "menu-link", href: placeUrl(it.id) + "#h-menus", "data-id": it.id },
      it.menus === 1 ? "1 checked item" : `All ${int(it.menus)} items`);

  // Where one menu item was read: the kind of source, the day it was checked and the source itself.
  function sourceLine(m) {
    if (m.sample) return el("p", { class: "dish-source" }, el("span", null, "Earlier sample"));
    return el("p", { class: "dish-source" },
      [CHANNEL[m.channel], m.checked && "Checked " + fmtDate(m.checked)].filter(Boolean).map((t) => el("span", null, t)),
      el("a", { class: "source", href: m.source, rel: "noopener noreferrer" }, el("span", { class: "vh" }, "Source "), m.host));
  }

  // The proof inside a card, shared by search, similar dishes and moods: each dish linked to its
  // line on the place page with its price and stated methods, then where it was read. Items read
  // from the same source in a row share one source line.
  function dishBlock(label, it, items, more, similar) {
    const runs = [];
    for (const m of items) {
      const key = [m.sample, m.channel, m.checked, m.source].join("\n");
      const last = runs[runs.length - 1];
      if (last && last.key === key) last.items.push(m);
      else runs.push({ key, items: [m] });
    }
    return el("div", { class: similar ? "dish-block is-similar" : "dish-block" },
      el("div", { class: "dish-head" }, el("span", { class: "dish-label" }, label), menuLink(it)),
      runs.map((run) => [
        el("ul", { class: "dish-items" }, run.items.map((m) => el("li", { class: m.sample ? "is-sample" : null },
          m.anchor
            ? el("a", { class: "dish-name", href: placeUrl(it.id) + "#" + m.anchor, "data-id": it.id }, m.dish)
            : el("span", { class: "dish-name" }, m.dish),
          m.price !== null && el("span", { class: "dish-price" }, money(m.price)),
          m.methods.length > 0 && el("span", { class: "dish-methods" }, m.methods.map(cap).join(" · "))))),
        sourceLine(run.items[0]),
      ]),
      more > 0 && el("p", { class: "dish-more" }, plural(more, "more matching item")));
  }

  // Menu items that matched the search. With the menu pick on, earlier samples drop out, and so does
  // the count of further items: the server's count mixes in samples.
  function foundBlock(hit, rep) {
    const items = state.menus ? hit.items.filter(isChecked) : hit.items;
    const label = items.some(isChecked) ? "Found on the menu" : "Found in an earlier sample";
    return dishBlock(label, rep, items, state.menus ? 0 : hit.count - items.length, false);
  }

  // The dishes that put one location under the picked foods: one per picked dish kind, a dish
  // named once, strongest proof first. Empty when no dish is picked or the cuisine line is the reason.
  function proofsFor(it) {
    const kinds = new Set([...state.food].flatMap((id) => guide.proves.get(id) || []));
    const seen = new Set();
    return [...kinds].map((k) => it.proof.get(k))
      .filter((p) => p && !seen.has(p.dish.toLowerCase()) && seen.add(p.dish.toLowerCase()))
      .sort((a, b) => Object.keys(PROOF).indexOf(a.from) - Object.keys(PROOF).indexOf(b.from))
      .slice(0, PROOFS);
  }

  // Why a restaurant is in a list picked by dish, one block for each place the dishes were read.
  // A checked item links to its line on the place page, which holds its source, and only that
  // block offers the rest of the checked menu.
  function proofBlocks(it, proofs) {
    return Object.keys(PROOF).map((from) => proofs.filter((p) => p.from === from)).filter((group) => group.length > 0)
      .map((group) => el("div", { class: "dish-block" },
        el("div", { class: "dish-head" }, el("span", { class: "dish-label" }, PROOF[group[0].from]), group[0].from === "menu" && menuLink(it)),
        el("ul", { class: "dish-items" }, group.map((p) => el("li", { class: p.from === "menu" ? null : "is-" + p.from },
          p.anchor
            ? el("a", { class: "dish-name", href: placeUrl(it.id) + "#" + p.anchor, "data-id": it.id }, p.dish)
            : el("span", { class: "dish-name" }, p.dish),
          p.price !== null && el("span", { class: "dish-price" }, money(p.price)))))));
  }

  function branchList(members, rep, all, found) {
    const filtered = members.length !== all;
    return el("details", { class: "extra-block branches", "data-key": rep.key, open: openKeys.has(rep.key) },
      el("summary", null, filtered ? `${int(members.length)} of ${int(all)} locations match` : plural(all, "location")),
      el("ul", { class: "branch-list" }, members.map((b) => {
        const hit = found && found.matches.get(b.id);
        return el("li", null,
          el("a", { class: "branch-link", href: placeUrl(b.id), "data-id": b.id }, [b.street, b.city].filter(Boolean).join(", ") || b.name),
          el("span", { class: "branch-facts" },
            distance(b),
            [b.price !== null ? "about " + dollars(b.price) : "no price", hit && !state.menus && plural(hit.count, "matching item"), b === rep && "Shown above"]
              .filter(Boolean).map((t) => el("span", null, t))));
      })));
  }

  // An exact name takes precedence over a different branch's dish evidence.
  function entry(members, found, wide) {
    const hitOf = (b) => (found && found.matches.get(b.id)) || null;
    const first = state.nearby || state.sort === "price" ? members[0] : members.find((b) => found?.exact.has(b.id));
    const rep = first || members.find(hitOf) || members.find((b) => proofsFor(b).length > 0) || members[0];
    const all = guide.byKey.get(rep.key).length;
    const name = members.length > 1 ? rep.brand : rep.name;
    const hit = hitOf(rep);
    const showHit = Boolean(hit) && (!state.menus || checkedHit(found, rep.id));
    const extras = [
      found?.exact.has(rep.id) && el("div", { class: "dish-head" },
        el("span", { class: "extra-label" }, "Name match"), !showHit && menuLink(rep)),
      showHit ? foundBlock(hit, rep) : proofBlocks(rep, proofsFor(rep)),
      members.length > 1 && branchList(members, rep, all, found),
      members.length === 1 && all > 1 && el("p", { class: "extra-block extra-label" }, `1 of ${int(all)} locations matches`),
    ].flat().filter(Boolean);
    return el("li", { class: "entry", "data-key": rep.key },
      wide ? tableRow(rep, name) : card(rep, name, members.length),
      extras.length > 0 && el("div", { class: "extra" }, extras));
  }

  // One dish a mood or a similar-dishes answer found, on the card of its restaurant.
  function dishEntry({ it, m }, label, similar, wide) {
    return el("li", { class: "entry", "data-key": it.key },
      wide ? tableRow(it, it.name) : card(it, it.name, 1),
      el("div", { class: "extra" }, dishBlock(label, it, [m], 0, similar)));
  }

  // ---- controls ------------------------------------------------------------

  function tierTiles() {
    return guide.tiers.map((tier, i) => el("button", { type: "button", class: "tier", "data-act": "tier", "data-tier": String(i), "aria-pressed": "false" },
      el("span", { class: "tier-signs" }, tier.signs),
      el("span", { class: "tier-range" }, tier.range),
      el("span", { class: "tier-n" })));
  }

  const moodButtons = (ids) => ids.map((id) => el("button", { type: "button", class: "mood", "data-act": "mood", "data-vibe": id, "aria-pressed": "false" }, VIBES[id]));

  function districtControl() {
    const select = el("select", { "aria-label": "Food district" },
      [...AREAS].map(([id, name]) => el("option", { value: id }, name)));
    select.addEventListener("change", () => {
      state.district = select.value;
      ui.list.replaceChildren(); // Do not leave another area's rows visible during a pending search.
      changed();
    });
    return el("label", { class: "block district" },
      el("span", { class: "block-head" },
        el("span", { class: "label" }, "Food district"), el("span", { class: "block-note" }, "restaurants")),
      el("span", { class: "district-select" }, select, chevron()));
  }

  function syncDistricts() {
    // Moods have their own short list. Count only the suggestions actually returned.
    const choices = state.mood ? asked.get("mood:" + state.mood)?.picks?.map(({ it }) => it) : pool;
    const counts = new Map();
    if (choices) for (const id of AREAS.keys()) counts.set(id, countChoice(choices, state, "district", id));
    for (const select of document.querySelectorAll(".district select")) {
      for (const option of select.options) {
        const id = option.value, n = counts.get(id);
        option.textContent = AREAS.get(id) + (choices ? ` (${int(n)})` : "");
        // Even with no direct search results, a district might have a Similar dish.
        option.disabled = Boolean(!state.q && id && id !== state.district && n === 0);
      }
      select.value = state.district;
      select.classList.toggle("is-set", Boolean(state.district));
    }
  }

  // The narrowing controls, built once for the desktop sidebar and once for the phone sheet.
  function narrowControls(withClear) {
    const menuHint = withClear ? "side-menu-hint" : "narrow-menu-hint";
    return [
      el("p", { class: "narrow-lede" }, "Each number is how many restaurants you get with your other picks."),
      districtControl(),
      el("div", { class: "block" },
        el("h3", { class: "label" }, "Food"),
        el("button", { type: "button", class: "food-line", "data-act": "food-open", "aria-haspopup": "dialog" },
          el("span", { class: "food-line-text" }, "Any food"), chevron())),
      el("div", { class: "block" },
        el("div", { class: "block-head" }, el("h3", { class: "label" }, "Price"), el("span", { class: "block-note" }, "one meal, per person")),
        el("div", { class: "tiers", role: "group", "aria-label": "Price" })),
      guide.menus && el("div", { class: "block" },
        el("h3", { class: "label" }, "Menu"),
        el("button", { type: "button", class: "check-row", "data-act": "menus", role: "checkbox",
          "aria-checked": "false", "aria-describedby": menuHint },
          el("span", { class: "check-box", "aria-hidden": "true" }, check()),
          el("span", { class: "check-text" }, "With a checked menu"),
          el("span", { class: "check-n" })),
        el("p", { class: "hint", id: menuHint }, "For places, any checked item counts. For dishes, a checked item must match your search.")),
      withClear && el("button", { type: "button", class: "text-button side-clear", "data-act": "clear", hidden: true }, "Clear all"),
    ];
  }

  // A count beside a choice. A choice that would show nothing is dimmed and inert unless it is on.
  function setChoice(button, n, on) {
    if (on) button.removeAttribute("aria-disabled");
    else if (n === 0) button.setAttribute("aria-disabled", "true");
    else button.removeAttribute("aria-disabled");
  }

  // Everything that shows a pick or a count on the start page, in the sidebar and in the filter sheets.
  function syncControls() {
    syncDistricts();
    for (const node of document.querySelectorAll(".food-line-text")) {
      node.textContent = foodText();
      node.closest("button").classList.toggle("is-set", state.food.size > 0);
    }
    ui.chipPrice.textContent = priceText();
    ui.chipPrice.closest("button").classList.toggle("is-set", state.price.size > 0);
    ui.chipMenus.hidden = !state.menus;
    for (const b of document.querySelectorAll('button[data-act="tier"]')) {
      const i = Number(b.dataset.tier);
      const n = countChoice(pool, state, "price", i);
      const on = state.price.has(i);
      b.setAttribute("aria-pressed", String(on));
      b.setAttribute("aria-label", `${cap(guide.tiers[i].long)}, ${plural(n, "restaurant")}`);
      b.querySelector(".tier-n").textContent = int(n);
      setChoice(b, n, on);
    }
    for (const b of document.querySelectorAll('button[data-act="menus"][role="checkbox"]')) {
      const n = countChoice(pool, state, "menus");
      b.setAttribute("aria-checked", String(state.menus));
      b.querySelector(".check-n").textContent = int(n);
      setChoice(b, n, state.menus);
    }
    for (const b of document.querySelectorAll('button[data-act="mood"]')) b.setAttribute("aria-pressed", String(b.dataset.vibe === state.mood));
    for (const b of document.querySelectorAll(".side-clear")) b.hidden = !(picked() || state.q);
    const n = total();
    const label = n ? `Show ${plural(n, "restaurant")}` : "No restaurant fits these picks";
    for (const b of [ui.foodShow, ui.narrowShow]) {
      b.textContent = label;
      setChoice(b, n, false);
    }
    // On the start page a typed search has not run yet, so the button names the search instead of a count.
    const typed = view === "start" && state.q;
    ui.startShow.textContent = typed ? `Search for “${state.q}”` : n && !picked() ? `Show all ${plural(n, "restaurant")}` : label;
    setChoice(ui.startShow, n, Boolean(typed));
    ui.qClear.hidden = !ui.q.value;
    if (ui.food.open) renderFood();
  }

  // ---- the food selector ---------------------------------------------------

  const holdsPick = (g) => state.food.has(g.id) || g.kinds.some((k) => state.food.has(k.id));

  function kindRow(id, label, also) {
    const n = countChoice(pool, state, "food", id);
    const on = state.food.has(id);
    const row = el("button", { type: "button", class: "kind-row", "data-act": "pick", "data-id": id, "data-focus": "kind-" + id, "aria-pressed": String(on) },
      el("span", { class: "kind-text" }, el("span", { class: "kind-name" }, label), also && el("span", { class: "kind-also" }, also)),
      on && el("span", { class: "kind-check", "aria-hidden": "true" }, check()),
      el("span", { class: "kind-n" }, int(n)));
    setChoice(row, n, on);
    return row;
  }

  // The open group: its restaurant kinds, then its dish kinds. The row that picks the whole group
  // leads the restaurants, or the dishes when the group is made of dishes, so it never reads as the
  // sum of rows it does not hold. A kind too small to list still shows while it is picked.
  function groupPane(g) {
    const also = (k) => {
      const rest = guide.parents.get(k.id).filter((label) => label !== g.label);
      return rest.length ? "also in " + both(rest) : "";
    };
    const rows = (dish) => g.kinds.filter((k) => k.dish === dish && (k.listed || state.food.has(k.id))).map((k) => kindRow(k.id, k.label, also(k)));
    const places = rows(false);
    const dishes = rows(true);
    const whole = kindRow(g.id, g.whole, "");
    return [
      !g.dishes && [el("p", { class: "kind-caption" }, "Restaurants"), whole, places],
      (g.dishes || dishes.length > 0) && [el("p", { class: "kind-caption" }, "Dishes, at any restaurant"), g.dishes && whole, dishes],
    ];
  }

  function renderFood() {
    ui.foodPills.replaceChildren(...[...state.food].map((id) => el("li", null,
      el("button", { type: "button", class: "pill", "data-act": "pick", "data-id": id, "aria-label": "Remove " + guide.labels.get(id) },
        guide.labels.get(id), cross()))));
    ui.foodContext.textContent = `Each number counts restaurants ${others("food") || "in the whole guide"}.`;
    const typed = foodView.typed;
    ui.foodSplit.hidden = Boolean(typed);
    ui.foodHits.hidden = !typed;
    if (typed) {
      const hits = suggest(guide.tree, typed);
      ui.foodHits.replaceChildren(
        hits.length ? "" : el("p", { class: "kind-caption" }, `No kind of food starts with “${typed}”.`),
        ...hits.map((hit) => kindRow(hit.id, hit.label, hit.groups.length ? "in " + both(hit.groups) : "food group")),
        el("button", { type: "button", class: "words-row", "data-act": "words" }, `Search dishes and places for “${typed}”`, arrow()));
      return;
    }
    const open = guide.tree.find((g) => g.id === foodView.group) || guide.tree[0];
    ui.foodGroups.replaceChildren(...guide.tree.map((g) => el("li", null,
      el("button", { type: "button", class: "group-tab", "data-act": "group", "data-id": g.id, "data-focus": "group-" + g.id, "aria-current": g === open ? "true" : null },
        el("span", { class: "group-name" }, g.label),
        holdsPick(g) && el("span", { class: "group-mark" }, el("span", { class: "vh" }, "has a pick"))))));
    ui.foodKinds.replaceChildren(...(open ? groupPane(open) : []).flat(Infinity).filter(Boolean));
  }

  function openFood() {
    const first = guide.tree.find(holdsPick) || guide.tree[0];
    foodView.group = first ? first.id : "";
    foodView.typed = "";
    ui.foodQ.value = "";
    renderFood();
    ui.food.showModal();
  }

  function closeSheets() {
    beforeNarrow = null;
    for (const sheet of [ui.food, ui.narrow]) if (sheet.open) sheet.close();
  }

  function dismiss(sheet) {
    if (sheet === ui.narrow && ui.food.open) ui.food.close();
    sheet.close();
    if (sheet !== ui.narrow || !beforeNarrow) return;
    const saved = beforeNarrow;
    beforeNarrow = null;
    Object.assign(state, saved.picks);
    ui.q.value = state.q;
    shown = saved.shown;
    openKeys = saved.openKeys;
    writeUrl(false);
    render();
    window.scrollTo({ top: saved.scroll, behavior: "instant" });
  }

  // ---- food kinds under the search box --------------------------------------

  function hideSuggest() {
    if (ui.suggest.hidden) return;
    ui.suggest.hidden = true;
    ui.suggest.replaceChildren();
  }

  // Kinds that match the typed text, counted in the whole guide: picking one replaces the text.
  function showSuggest() {
    const typed = ui.q.value.trim();
    const hits = typed.length >= 2 ? suggest(guide.tree, typed).filter((hit) => !state.food.has(hit.id)).slice(0, SUGGESTIONS) : [];
    if (!hits.length) return hideSuggest();
    const everything = poolFor(null);
    ui.suggest.replaceChildren(...hits.map((hit) => el("li", null,
      el("button", { type: "button", class: "suggest-row", "data-act": "suggestion", "data-id": hit.id },
        el("span", { class: "kind-text" },
          el("span", { class: "kind-name" }, hit.label),
          el("span", { class: "kind-also" }, hit.groups.length ? "in " + both(hit.groups) : "food group")),
        el("span", { class: "kind-n" }, int(countChoice(everything, state, "food", hit.id)))))));
    ui.suggest.hidden = false;
  }

  // ---- moods and similar dishes ----------------------------------------------
  // Both ask /api/explore for dishes from checked menus across the whole guide. A mood is matched on
  // the server from dish names. A phrase is sent only when the reader asks for similar dishes, in
  // the request body and never in an address.

  // Retain distinct branches in the cache. Group by brand only after applying the picks.
  function readPicks(list, seen) {
    const out = [];
    for (const p of Array.isArray(list) ? list : []) {
      const it = p && typeof p.id === "string" ? guide.byId.get(p.id) : null;
      const m = it && p.item && p.item.kind === "menu" ? readItem(p.item) : null;
      if (!m || seen.has(it.id) || out.length >= PICKS) continue;
      seen.add(it.id);
      out.push({ it, m });
    }
    return out;
  }

  function ask(key, body) {
    if (asking && asking.key === key) return;
    if (asking) asking.ctrl.abort();
    const job = { key, ctrl: new AbortController() };
    asking = job;
    fetch("/api/explore", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(body),
      signal: job.ctrl.signal,
    })
      .then((res) => {
        if (res.status === 429) return { status: "limited" };
        if (res.status === 503) return { status: "unavailable" };
        if (!res.ok) throw new Error(String(res.status));
        return res.json();
      })
      .then((data) => {
        const seen = new Set();
        const direct = readPicks(data && data.direct, seen);
        const related = readPicks(data && data.related, seen);
        // A phrase's direct matches are the search results already in the list, so only its related dishes are shown.
        asked.set(key, {
          status: data && typeof data.status === "string" ? data.status : "",
          picks: "vibe" in body ? [...direct, ...related] : related,
          direct: direct.length > 0,
        });
      })
      .catch(() => {
        if (!job.ctrl.signal.aborted) asked.set(key, { failed: true });
      })
      .finally(() => {
        if (asking !== job) return;
        asking = null;
        if (!job.ctrl.signal.aborted) render();
      });
  }

  const similarKey = () => "similar:" + state.q;
  const askSimilar = () => {
    asked.delete(similarKey());
    const body = { query: state.q };
    if (!guide.live) body.local = true;
    else if (guide.typesafe) body.typesafe = true;
    ask(similarKey(), body);
    render();
  };

  // What the similar-dishes panel says: [title, text, show the ask button, offer moods].
  function similarCopy(answer, n, more) {
    const q = `“${state.q}”`;
    const have = `${plural(n, more + "restaurant")} ${n === 1 ? "has" : "have"}`;
    if (!answer) {
      return ["Look for dishes that mean the same thing.",
        "Compares your phrase with checked menus and keeps your filters.", true, false];
    }
    if (answer.failed) return ["Similar dishes could not load.", "Check your connection and try again.", true, false];
    if (answer.status === "limited") {
      return ["Similar dishes have reached their limit for now.",
        (n ? "The dishes below match by words only. " : "") + "Try again later, or pick a mood.", false, true];
    }
    if (answer.status === "unavailable") {
      return ["Similar dishes are unavailable right now.",
        (n ? "The dishes below match by words only. " : "") + "Search and moods still work.", false, true];
    }
    if (!n) {
      // With no direct match either, the phrase may be one the server declines: a diet, an allergy or an exclusion.
      return answer.direct
        ? [`No other dish is close to ${q}.`, "Try other words, or pick a mood.", false, true]
        : [`No checked dish is close to ${q}.`,
          "Similar dishes go by dish names only, so they cannot answer for a diet or an allergy. Try other words, or pick a mood.", false, true];
    }
    if (answer.status === "ok") {
      return [`${have} a dish close to ${q}.`,
        "Matched by meaning. The menu may use other words, so each card shows the dish it found.", false, false];
    }
    return [`${have} a dish with related words.`, "Matched by the words on menus in this guide.", false, false];
  }

  // Shown under a search. Restaurants already in the list with a matching checked item are left out.
  function renderSimilar(found, groups, wide) {
    const key = similarKey();
    const answer = asked.get(key);
    const waiting = Boolean(asking && asking.key === key);
    const inList = new Set(groups.filter((g) => g.some((b) => checkedHit(found, b.id))).map((g) => g[0].key));
    const candidates = answer?.picks?.filter((p) => !inList.has(p.it.key)) || [];
    const picks = similarMatches(candidates, state);
    const outside = state.nearby && !picks.length && similarMatches(candidates, { ...state, nearby: null }).length;
    const [title, text, canAsk, moods] = outside
      ? [`None of these suggestions fit within ${plural(state.nearby.radius, "mile")}.`,
        "Try a larger radius or turn off Around here.", false, false]
      : candidates.length && !picks.length
      ? ["No similar dishes fit your picks.", "Try widening the list. Individual dish prices can differ.", false, false]
      : similarCopy(answer, picks.length, groups.length ? "more " : "");
    ui.similarTitle.textContent = title;
    ui.similarText.textContent = text;
    if (canAsk && guide.live) {
      ui.similarText.textContent += guide.typesafe
        ? " This sends your phrase to OpenAI and may send it with dish names and cooking methods to TypeSafe."
        : " This sends your phrase to OpenAI.";
    }
    ui.similarAsk.hidden = !canAsk;
    ui.similarAsk.textContent = answer && answer.failed ? "Try again" : "Find similar dishes";
    if (waiting) ui.similarAsk.setAttribute("aria-disabled", "true");
    else ui.similarAsk.removeAttribute("aria-disabled");
    ui.similarNote.hidden = !waiting;
    ui.similarMoods.hidden = !moods;
    ui.similarList.classList.toggle("is-table", wide);
    ui.similarList.replaceChildren(...picks.map((p) => dishEntry(p, "Similar dish", true, wide)));
    ui.similar.hidden = false;
  }

  // ---- render --------------------------------------------------------------

  function busy(on) {
    ui.list.inert = on;
    ui.list.classList.toggle("is-busy", on);
    if (on) ui.section.setAttribute("aria-busy", "true");
    else ui.section.removeAttribute("aria-busy");
  }

  function showNotice(text, action, label) {
    ui.noticeText.textContent = text;
    ui.noticeAction.dataset.action = action || "";
    ui.noticeAction.textContent = label || "";
    ui.noticeAction.hidden = !action;
    ui.notice.hidden = false;
  }

  // Parts of the list view that only a settled list fills. Each render starts from them hidden.
  function resetList() {
    for (const node of [ui.notice, ui.help, ui.paging, ui.widen, ui.similar, ui.sub]) node.hidden = true;
    ui.position.textContent = "";
  }

  // One row per pick the reader could drop, with the restaurants the wider list would hold. A drop
  // that adds no restaurant is left out. With several picks, a last row clears them all.
  function renderWiden() {
    const now = total();
    const drops = [
      state.nearby && ["nearby", { ...state, nearby: null }, ["Turn off Around here"]],
      state.district && ["district", { ...state, district: "" }, ["All areas"]],
      state.food.size && ["food", { ...state, food: new Set() }, ["Any food", state.price.size && `at ${priceText()}`, state.menus && "with a checked menu"]],
      state.price.size && ["price", { ...state, price: new Set() }, [foodText(), "at any price", state.menus && "with a checked menu"]],
      state.menus && ["menus", { ...state, menus: false }, [foodText(), state.price.size && `at ${priceText()}`, "with or without a checked menu"]],
    ].filter(Boolean);
    const row = (act, key, words, n) => el("li", null,
      el("button", { type: "button", class: "widen-row", "data-act": act, "data-drop": key, "data-focus": "widen-" + key },
        el("span", { class: "widen-text" }, words), n !== null && el("span", { class: "widen-n" }, int(n)), arrow()));
    const rows = [
      ...drops.map(([facet, picks, words]) => [facet, words.filter(Boolean).join(" "), total(picks)])
        .filter(([, , n]) => n > now).map(([facet, words, n]) => row("widen", facet, words, n)),
      state.q && row("unsearch", "q", `Without the search for “${state.q}”`, null),
      drops.length + (state.q ? 1 : 0) > 1 && row("clear", "all", "Every restaurant in the guide", guide.byKey.size),
    ].filter(Boolean);
    ui.widenList.replaceChildren(...rows);
    ui.widen.hidden = !rows.length;
  }

  function renderMood(wide) {
    const key = "mood:" + state.mood;
    const answer = asked.get(key);
    ui.count.textContent = VIBES[state.mood] + (state.district ? " in " + AREAS.get(state.district) : "");
    ui.sub.hidden = false;
    if (!answer) {
      ask(key, { vibe: state.mood });
      busy(true);
      ui.sub.textContent = "Looking through checked menus…";
      return;
    }
    busy(false);
    const picks = similarMatches(answer.picks || [], state);
    ui.listHead.hidden = !picks.length;
    ui.list.replaceChildren(...picks.map((p) => dishEntry(p, "On the menu", false, wide)));
    if (answer.failed) {
      ui.sub.hidden = true;
      return showNotice("This mood could not load.", "retry", "Try again");
    }
    ui.sub.textContent = picks.length
      ? `${dishes(picks.length)} from checked menus, one from each restaurant.`
      : state.nearby ? "No suggestions nearby. Increase the radius or turn off Around here."
      : state.district ? "No suggestions in this district. Try All areas or another mood." : "No checked dishes fit this mood right now.";
    return picks.length;
  }

  // These are explicit next steps. Typing alone never asks Explore for a mood
  // or a phrase, guesses a city or treats a budget as part of an address.
  function renderHint(hint) {
    cancelSearch();
    busy(false);
    pool = poolFor(null);
    syncControls();
    ui.browse.classList.add("is-hint");
    ui.chips.hidden = ui.tools.hidden = ui.listHead.hidden = true;
    ui.list.replaceChildren();
    const offer = (text, button, choice) => {
      ui.help.replaceChildren(el("p", null, text), ...[choice, button].filter(Boolean));
      ui.help.hidden = false;
    };
    if (hint.mood) {
      ui.count.textContent = "Try a mood";
      return offer("A mood shows dishes from checked menus and keeps your area filters.",
        moodButtons([hint.mood])[0]);
    }
    const action = el("button", { type: "button", class: "secondary", "data-act": "hint" });
    const choose = (label, options) => {
      const field = el("select", { class: "secondary", "aria-label": label },
        el("option", { value: "" }, label), options);
      action.disabled = true;
      field.addEventListener("change", () => { action.disabled = !field.value; });
      return field;
    };
    const what = hint.q || "restaurants";
    if (hint.price) {
      ui.count.textContent = "Try a meal price";
      const price = hint.price.length > 1 ? `under $${guide.limits[hint.price.length - 1]}` : guide.tiers[hint.price[0]]?.long;
      action.textContent = price ? `Show ${what} · ${price}` : `Show ${what}`;
      const choice = !price && choose("Choose a price", guide.tiers.map((tier, i) => el("option", { value: i }, tier.long)));
      return offer("Price filters use the estimate for one meal per person. Individual dish prices can differ.", action, choice);
    }
    const hours = "The guide can’t confirm what’s open now. Check today’s listed hours and call before you go.";
    if (hint.city) {
      ui.count.textContent = "Search by city";
      action.textContent = `Show ${what} in this city`;
      const cities = [...new Set(guide.records.map((it) => it.city).filter(Boolean))].sort(byText);
      const choice = choose("Choose a city", cities.map((city) => el("option", { value: city }, city)));
      return offer("Use Around here for distance, or choose a city." + (hint.hours ? " " + hours : ""), action, choice);
    }
    ui.count.textContent = "See listed hours";
    action.textContent = `Show ${what}`;
    offer(hours, action);
  }

  function renderList(wide) {
    const q = state.q;
    const found = q ? searches.get(q) : null;
    const hint = q && searchHint(q, guide.limits, VIBES);
    // Keep ordinary searches for mood words (such as brunch) when they find places.
    if (hint && (!hint.mood || found?.ids.size === 0)) return renderHint(hint);
    if (q && !found) {
      syncControls(); // counts keep the last settled list until this search answers
      if (failed === q) {
        busy(false);
        ui.list.replaceChildren();
        ui.count.textContent = "Search unavailable";
        showNotice("Search could not load.", "retry", "Try again");
      } else {
        // Earlier rows stay dimmed and inert until this query's reply arrives.
        search(q);
        busy(true);
        ui.count.textContent = "Searching…";
      }
      return;
    }
    busy(false);
    pool = poolFor(found);
    syncControls();
    const groups = matchingGroups(found);
    const visible = groups.slice(0, shown);
    const n = groups.length;
    ui.tools.hidden = ui.listHead.hidden = !n;
    ui.list.replaceChildren(...visible.map((g) => entry(g, found, wide)));

    const onMenu = q ? groups.filter((g) => g.some((b) => checkedHit(found, b.id))).length : 0;
    const named = q && groups.some((g) => g.some((b) => found.exact.has(b.id)));
    ui.sort.options[0].textContent = named ? SORT_LABEL.exact : onMenu ? SORT_LABEL.query : SORT_LABEL.browse;
    if (!n) ui.count.textContent = q && !pool.length ? "No dish, place or street uses those words." : "No restaurant fits all of your picks.";
    else if (!q) ui.count.textContent = plural(n, "restaurant") + (state.district ? " in " + AREAS.get(state.district) : "");
    else ui.count.textContent = `${plural(n, "restaurant")} ${n === 1 ? "matches" : "match"} “${q}”.`;
    if (!n && state.nearby && pool.length) {
      ui.sub.textContent = "Try a wider radius or turn off Around here to include locations without distances.";
      ui.sub.hidden = false;
    }
    if (onMenu) {
      const first = !state.nearby && !state.sort && !named && onMenu < n;
      ui.sub.textContent = `${int(onMenu)} ${onMenu === 1 ? "has" : "have"} a matching checked item${first ? ", listed first" : ""}.`;
      ui.sub.hidden = false;
    }

    ui.position.textContent = n > visible.length ? `1 to ${int(visible.length)} of ${int(n)}` : "";
    ui.paging.hidden = !n;
    ui.shown.textContent = visible.length < n ? `${int(visible.length)} of ${int(n)} shown` : n === 1 ? "1 result shown" : `All ${int(n)} shown`;
    ui.more.hidden = ui.narrowOpen.hidden = visible.length >= n;
    ui.more.textContent = `Show ${Math.min(page(), n - visible.length)} more`;
    if (visible.length >= n) renderWiden();
    if (q) renderSimilar(found, groups, wide);
    return n;
  }

  function render() {
    if (!guide) return;
    const listing = view === "list";
    ui.intro.hidden = ui.start.hidden = listing;
    ui.browse.hidden = !listing;
    if (!listing) {
      pool = poolFor(null);
      return syncControls();
    }
    const wide = WIDE.matches;
    const mood = Boolean(state.mood);
    ui.list.classList.toggle("is-table", wide);
    ui.browse.classList.remove("is-hint");
    ui.browse.classList.toggle("is-mood", mood);
    ui.chips.hidden = ui.tools.hidden = mood;
    ui.listHead.hidden = false;
    ui.moodBar.hidden = !mood;
    ui.sort.value = state.nearby?.nearest ? "nearest" : state.sort;
    resetList();
    if (mood) {
      pool = poolFor(null);
      syncControls();
    }
    const matches = mood ? renderMood(wide) : renderList(wide);
    showNearbyCount(matches);
    restoreView();
  }

  // A query still waiting on its debounce counts as typed. The search box stays in view while a
  // mood is shown, so a search or a pick made there leaves the mood and runs as its own list.
  function settlePicks() {
    if (timer) state.q = ui.q.value.trim().slice(0, MAX_Q);
    clearTimeout(timer);
    timer = 0;
    if (state.nearby) state.q = withoutLocationHint(state.q);
    state.mood = moodKept(state);
  }

  function resetRows() {
    shown = page();
    openKeys = new Set();
    restore = null;
  }

  // A change of picks starts again from the first step of the list. With enter, a change made on
  // the start page also opens the list.
  function changed(enter) {
    settlePicks();
    // Never edit the input on a typing pause. "Near Me" can still become "near Mercedes".
    if (state.nearby && (enter || document.activeElement !== ui.q)) ui.q.value = state.q;
    const entering = Boolean(enter) && view === "start";
    if (entering) view = "list";
    resetRows();
    failed = "";
    if (!state.q) cancelSearch();
    writeUrl(entering);
    render();
    if (entering) window.scrollTo({ top: 0, behavior: "instant" });
  }

  // ---- actions ---------------------------------------------------------------
  // Every button names its action in data-act. One listener runs them.

  function clearPicks(district = "") {
    Object.assign(state, { q: "", district, food: new Set(), price: new Set(), menus: false, mood: "" });
    ui.q.value = "";
  }

  const ACTIONS = {
    locate() {
      // Safari may not focus a tapped button. Give the dialog a return target.
      ui.locate.focus({ preventScroll: true });
      ui.locationPrompt.showModal();
    },
    "use-location"() {
      if (!ui.locationPrompt.open || locating) return;
      ui.locationPrompt.close();
      requestLocation(); // Keep the browser request in the confirmation click.
    },
    "nearby-clear"() {
      const active = Boolean(state.nearby);
      forgetNearby();
      if (active) changed();
      else render();
    },
    tier(b) {
      toggle(state.price, Number(b.dataset.tier));
      changed();
    },
    menus() {
      state.menus = !state.menus;
      changed();
    },
    "food-open": openFood,
    "narrow-open"() {
      if (locating) ACTIONS["nearby-clear"]();
      const picks = { ...state, price: new Set(state.price), food: new Set(state.food) };
      beforeNarrow = { picks, shown, openKeys, scroll: window.scrollY };
      ui.narrow.showModal();
    },
    close(b) {
      dismiss(b.closest("dialog"));
    },
    group(b) {
      foodView.group = b.dataset.id;
      renderFood();
    },
    pick(b) {
      const id = b.dataset.id;
      toggle(state.food, id);
      // A kind picked from typed text opens a group that lists it, so the pick stays in view.
      const home = foodView.typed && guide.tree.find((g) => g.id === id || g.kinds.some((k) => k.id === id));
      if (home) foodView.group = home.id;
      foodView.typed = "";
      ui.foodQ.value = "";
      changed();
    },
    // A kind picked under the search box replaces the typed words and opens the list.
    suggestion(b) {
      clearTimeout(timer);
      timer = 0;
      state.food.add(b.dataset.id);
      state.q = "";
      ui.q.value = "";
      // Leave the option before removing it. A focused button's removal fires
      // focusout synchronously and would try to clear the same list twice.
      ui.q.focus({ preventScroll: true });
      hideSuggest();
      changed(true);
    },
    // The words typed in the food selector, sent to the main search instead.
    words() {
      state.q = foodView.typed.slice(0, MAX_Q);
      ui.q.value = state.q;
      ACTIONS.show();
    },
    show() {
      const narrow = ui.narrow.open;
      if (narrow && urlFor(beforeNarrow.picks, view) === urlFor(state, view)) return dismiss(ui.narrow);
      closeSheets();
      hideSuggest();
      changed(true);
      if (narrow) {
        ui.count.focus({ preventScroll: true });
        ui.count.scrollIntoView({ block: "start", behavior: "instant" });
      }
    },
    clear() {
      if (state.nearby || locating) {
        closeSheets();
        forgetNearby();
      }
      clearPicks();
      changed();
    },
    unsearch() {
      clearTimeout(timer);
      timer = 0;
      state.q = "";
      ui.q.value = "";
      hideSuggest();
      changed();
      ui.q.focus();
    },
    hint() {
      const hint = searchHint(state.q, guide.limits, VIBES);
      if (!hint || hint.mood) return;
      const choice = ui.help.querySelector("select")?.value;
      if (hint.price) state.price = new Set(hint.price.length ? hint.price : [Number(choice)]);
      const city = hint.city ? (hint.q ? " in " : "") + choice : "";
      state.q = ui.q.value = hint.q.slice(0, MAX_Q - city.length) + city;
      changed(true);
      ui.count.focus();
    },
    widen(b) {
      if (b.dataset.drop === "nearby") return ACTIONS["nearby-clear"]();
      if (b.dataset.drop === "district") state.district = "";
      else if (b.dataset.drop === "menus") state.menus = false;
      else state[b.dataset.drop] = new Set();
      changed();
    },
    // A mood keeps the district and clears the other picks. The pressed mood turns off.
    mood(b) {
      const vibe = b.dataset.vibe === state.mood ? "" : b.dataset.vibe;
      clearPicks(state.district);
      state.mood = Object.hasOwn(VIBES, vibe) ? vibe : "";
      changed(true);
    },
    similar: askSimilar,
    more() {
      const before = shown;
      shown += page();
      render();
      const next = ui.list.children[before];
      if (next) next.querySelector("a").focus();
    },
    // The notice button retries a failed search or mood, or reloads the guide.
    notice() {
      if (ui.noticeAction.dataset.action === "reload") return start();
      if (!guide) return;
      failed = "";
      asked.delete("mood:" + state.mood);
      render();
    },
  };

  const plainClick = (e) => e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;

  function wireActions() {
    document.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-act]");
      if (!b || b.getAttribute("aria-disabled") === "true" || !Object.hasOwn(ACTIONS, b.dataset.act)) return;
      const focus = b.dataset.focus;
      ACTIONS[b.dataset.act](b);
      // A rebuilt list replaces the button that was pressed. Focus moves to the one that took its place.
      if (focus && !b.isConnected) document.querySelector(`[data-focus="${focus}"]`)?.focus({ preventScroll: true });
    });
  }

  function wire() {
    // The typed query is state at once, so any other control acting before the debounce keeps it.
    // Only the URL write, search and render wait. On the start page nothing is searched until asked.
    ui.q.addEventListener("input", () => {
      state.q = ui.q.value.trim().slice(0, MAX_Q);
      showNearbyCount();
      clearTimeout(timer);
      timer = setTimeout(changed, DEBOUNCE);
      ui.qClear.hidden = !ui.q.value;
      showSuggest();
    });
    ui.q.addEventListener("focus", showSuggest);
    ui.q.addEventListener("blur", () => {
      if (state.nearby && !timer) ui.q.value = state.q;
    });
    ui.q.addEventListener("keydown", (e) => {
      if (e.key === "Escape") hideSuggest();
    });
    ui.form.addEventListener("focusout", (e) => {
      if (!ui.form.contains(e.relatedTarget)) hideSuggest();
    });
    // A tap on a suggestion must not blur the box first, or the list would close under the finger.
    ui.suggest.addEventListener("pointerdown", (e) => e.preventDefault());
    ui.form.addEventListener("submit", (e) => {
      e.preventDefault();
      state.q = ui.q.value.trim().slice(0, MAX_Q);
      hideSuggest();
      changed(true);
    });
    ui.sort.addEventListener("change", () => {
      if (state.nearby) state.nearby.nearest = ui.sort.value === "nearest";
      if (ui.sort.value !== "nearest") state.sort = ui.sort.value;
      changed();
    });
    ui.radius.addEventListener("change", () => {
      if (!state.nearby) return;
      state.nearby.radius = Number(ui.radius.value);
      ui.list.replaceChildren();
      // Radius is local. Don't rewrite the URL or retry a failed search.
      resetRows();
      if (!timer) render();
    });
    ui.foodQ.addEventListener("input", () => {
      foodView.typed = ui.foodQ.value.trim();
      renderFood();
    });
    for (const sheet of [ui.food, ui.narrow, ui.locationPrompt]) {
      // A click on the backdrop lands on the dialog itself, outside its content.
      sheet.addEventListener("click", (e) => {
        if (e.target === sheet) dismiss(sheet);
      });
      sheet.addEventListener("cancel", (e) => {
        e.preventDefault();
        dismiss(sheet);
      });
    }
    // Remember the shown rows, open branch lists and scroll so the back button returns here.
    for (const list of [ui.list, ui.similarList]) {
      list.addEventListener("click", (e) => {
        const a = e.target.closest("a[data-id]");
        if (!a) return;
        if (timer) {
          settlePicks();
          writeUrl(false);
        }
        saveView({ href: a.getAttribute("href"), branch: a.classList.contains("branch-link"), similar: list === ui.similarList });
      });
    }
    window.addEventListener("pagehide", () => {
      ui.locationPrompt.close();
      if (state.nearby || locating) {
        closeSheets();
        forgetNearby();
        return;
      }
      if (guide && view === "list" && !restore) saveView(history.state?.focus);
    });
    window.addEventListener("pageshow", (event) => {
      if (event.persisted && view === "list") {
        restore = history.state;
        render();
      }
    });
    // toggle does not bubble, so listen in the capture phase.
    ui.list.addEventListener("toggle", (e) => {
      const d = e.target;
      if (!d.matches || !d.matches("details.branches")) return;
      if (d.open) openKeys.add(d.dataset.key);
      else openKeys.delete(d.dataset.key);
    }, true);
    WIDE.addEventListener("change", () => {
      closeSheets();
      render();
    });
    // Back or forward to an entry with other picks reads them from its address.
    // A hash-only step with the same picks keeps the shown rows and open branch lists.
    window.addEventListener("popstate", () => {
      ui.locationPrompt.close();
      const next = parseUrl();
      if (urlFor(next.picks, next.view) === urlFor(state, view)) {
        if (locating) ACTIONS["nearby-clear"]();
        return;
      }
      if (state.nearby || locating) forgetNearby();
      clearTimeout(timer);
      timer = 0;
      // The start page keeps its picks out of the address, so going back to it keeps the picks in hand.
      if (next.view === "start") Object.assign(state, { sort: "", mood: "" });
      else Object.assign(state, next.picks);
      view = next.view;
      ui.q.value = state.q;
      resetRows();
      failed = "";
      if (!state.q) cancelSearch();
      closeSheets();
      hideSuggest();
      render();
    });
  }

  // Links to /#about and /#agents open their panel in place, keeping the picks.
  function wireHashLinks() {
    document.addEventListener("click", (e) => {
      const a = e.target.closest('a[href^="/#"]');
      if (!a || !plainClick(e) || location.pathname !== "/") return;
      e.preventDefault();
      location.hash = a.getAttribute("href").slice(2);
    });
  }

  function wireCopy() {
    for (const button of document.querySelectorAll("button.copy")) {
      button.addEventListener("click", async () => {
        const source = $(button.dataset.copy);
        const done = (text) => {
          button.textContent = text;
          setTimeout(() => (button.textContent = "Copy"), 1800);
        };
        try {
          await navigator.clipboard.writeText(source.textContent);
          done("Copied");
        } catch {
          const range = document.createRange();
          range.selectNodeContents(source);
          const sel = window.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          done("Selected");
        }
      });
    }
  }

  // ---- start ---------------------------------------------------------------

  let loading = false;

  // Controls whose rows come from the guide: price tiles, moods, and the narrowing controls for the
  // sidebar and the phone sheet.
  function build() {
    $("nearby").hidden = false;
    syncNearby();
    ui.start.prepend(districtControl(), el("p", { class: "hint" }, "Pick a featured district or keep All areas for the full guide."));
    ui.side.replaceChildren(...narrowControls(true).filter(Boolean));
    ui.narrowBody.replaceChildren(...narrowControls(false).filter(Boolean));
    for (const box of document.querySelectorAll(".tiers")) box.replaceChildren(...tierTiles());
    for (const box of document.querySelectorAll(".start .moods")) box.replaceChildren(...moodButtons(Object.keys(VIBES)));
    ui.moodBar.replaceChildren(...moodButtons(Object.keys(VIBES)),
      el("button", { type: "button", class: "text-button", "data-act": "clear" }, "See all restaurants"));
    ui.similarMoods.replaceChildren(...moodButtons(FALLBACK_MOODS));
    ui.keyPrice.textContent = `An estimate for one meal per person, before tax and tip. ${both(guide.tiers.map((t) => `${t.signs} is ${t.long}`))}.`;
  }

  async function start() {
    if (loading || guide) return;
    loading = true;
    ui.notice.hidden = true;
    ui.summary.textContent = "Loading the guide…";
    try {
      const res = await fetch("/api/guide", { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(String(res.status));
      guide = load(await res.json());
    } catch {
      loading = false;
      ui.summary.textContent = "The guide could not load.";
      ui.count.textContent = "Not loaded";
      ui.intro.hidden = ui.start.hidden = true;
      ui.browse.hidden = false;
      showNotice("The guide could not load.", "reload", "Try again");
      return;
    }
    ui.summary.textContent = `${plural(guide.byKey.size, "restaurant")} across the Rio Grande Valley` +
      (guide.updated ? ` · Updated ${fmtDate(guide.updated)}` : "");
    build();
    const first = parseUrl();
    Object.assign(state, first.picks);
    view = first.view;
    ui.q.value = state.q;
    const st = history.state || {};
    if (state.q && st.related?.q === state.q) {
      asked.set(similarKey(), {
        status: str(st.related.status), direct: st.related.direct === true,
        picks: readPicks(st.related.items, new Set()),
      });
    }
    shown = Number.isInteger(st.shown) && st.shown > 0 ? st.shown : page();
    openKeys = new Set(Array.isArray(st.open) ? st.open.filter((k) => typeof k === "string") : []);
    restore = st;
    wire();
    // The page ships these disabled, so nothing typed or picked before the guide loads is lost.
    for (const node of [ui.q, ui.sort, ui.startShow, ...document.querySelectorAll(".food-line")]) node.disabled = false;
    render();
    // The page started, so the plain reload link for a stuck start is no longer needed.
    $("reload")?.remove();
  }

  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  wireActions();
  wireHashLinks();
  wireCopy();
  start();
})();
