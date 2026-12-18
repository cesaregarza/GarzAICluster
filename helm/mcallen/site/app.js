"use strict";
// Valley Table home page. Every string from the server reaches the page through
// textContent or setAttribute. Place links are /place/ID, built with encodeURIComponent.
(() => {
  const PAGE = 20;
  const MAX_Q = 120;
  const SEARCH_CACHE = 40;
  const DEBOUNCE = 200;
  const SVG = "http://www.w3.org/2000/svg";
  const WIDE = window.matchMedia("(min-width: 1100px)");
  const TOP = { city: 5, cuisine: 8 }; // sidebar rows before "more"
  const BANDS = [
    ["<$10", "Under $10"],
    ["$10–15", "$10 to $15"],
    ["$15–25", "$15 to $25"],
    ["$25+", "$25 and over"],
    ["no price", "No price"],
  ];
  const LIMITS = [10, 15, 25];
  const NO_PRICE = 4;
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

  const $ = (id) => document.getElementById(id);
  const ui = {
    summary: $("summary"), form: $("search"), q: $("q"), median: $("median"), bands: $("bands"),
    city: $("city"), cuisine: $("cuisine"), sort: $("sort"),
    cityList: $("city-list"), cityMore: $("city-more"), cuisineList: $("cuisine-list"), cuisineMore: $("cuisine-more"),
    section: $("results-section"), count: $("list-title"), active: $("active"), activeList: $("active-list"), clear: $("clear"),
    list: $("list"), notice: $("notice"), noticeText: $("notice-text"), noticeAction: $("notice-action"),
    paging: $("paging"), more: $("more"), position: $("position"),
  };

  // ---- state ---------------------------------------------------------------

  let guide = null; // { records, byKey, cities, cuisines, bands, unit }
  const state = { q: "", city: "", cuisine: "", band: "", sort: "" };
  let shown = PAGE;
  let openKeys = new Set(); // branch lists the reader has expanded
  const expanded = { city: false, cuisine: false }; // sidebar "more" lists
  let restore = null; // scroll and focus to apply after the first settled render
  let timer = 0; // pending search-box filter
  const searches = new Map(); // query -> { ids: Set, matches: Map }
  let inflight = null; // { q, ctrl }
  let failed = ""; // query whose last request failed

  // ---- helpers -------------------------------------------------------------

  const str = (v) => (typeof v === "string" ? v.trim() : "");
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const day = (v) => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : "");
  const methods = (v) => (Array.isArray(v) ? [...new Set(v.filter((m) => METHODS.has(m)))] : []);
  const channel = (v) => (Object.hasOwn(CHANNEL, v) ? v : null);
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const int = (n) => n.toLocaleString("en-US");
  const plural = (n, word) => `${int(n)} ${word}${n === 1 ? "" : "s"}`;
  const money = (v) => "$" + (Number.isInteger(v) ? String(v) : v.toFixed(2));
  const dollars = (v) => "$" + int(Math.round(v));
  const placeUrl = (id) => "/place/" + encodeURIComponent(id);
  const byText = (a, b) => a.localeCompare(b, "en", { sensitivity: "base" });

  function band(price) {
    if (price === null) return NO_PRICE;
    const i = LIMITS.findIndex((limit) => price < limit);
    return i === -1 ? LIMITS.length : i;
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

  const chevron = () => svg("svg", { class: "chevron", "aria-hidden": "true", viewBox: "0 0 12 8", focusable: "false" },
    svg("path", { d: "M1 1l5 5 5-5", fill: "none", stroke: "currentColor", "stroke-width": "2" }));

  // ---- data ----------------------------------------------------------------

  function normalize(r, index) {
    const price = num(r.price);
    const it = {
      index,
      id: typeof r.id === "string" ? r.id : "",
      name: str(r.name) || "Unnamed place",
      brand: str(r.brand),
      street: str(r.street),
      city: str(r.city),
      cuisine: str(r.cuisine),
      food: str(r.food),
      price: price !== null && price >= 0 ? price : null,
      activity: Object.hasOwn(NOTES, r.activity) ? r.activity : r.activity === "recent" ? "recent" : "unknown",
      facets: Array.isArray(r.facets) ? r.facets.filter((f) => typeof f === "string" && f) : [],
      listed: str(r.listed),
    };
    it.band = band(it.price);
    it.key = it.brand ? "b:" + it.brand : "i:" + it.id;
    return it;
  }

  // Restaurants per value, so each number equals the rows that choice shows.
  function counts(records, pick) {
    const m = new Map();
    for (const it of records) {
      for (const v of pick(it)) if (v) m.set(v, (m.get(v) || new Set()).add(it.key));
    }
    return [...m].map(([v, keys]) => [v, keys.size]).sort((a, b) => b[1] - a[1] || byText(a[0], b[0]));
  }

  function load(data) {
    if (!data || !Array.isArray(data.restaurants)) throw new Error("bad guide");
    const seen = new Set();
    const records = data.restaurants
      .filter((r) => r && typeof r === "object")
      .map(normalize)
      .filter((it) => it.id && !seen.has(it.id) && seen.add(it.id));
    const byKey = new Map();
    for (const it of records) byKey.set(it.key, [...(byKey.get(it.key) || []), it]);
    const cuisines = counts(records, (it) => it.facets);
    // "Other" sits last, as a catch-all.
    cuisines.sort((a, b) => (a[0] === "Other") - (b[0] === "Other"));
    const bands = Array.isArray(data.bands) && data.bands.length === BANDS.length && data.bands.every((n) => Number.isInteger(n) && n >= 0)
      ? data.bands
      : BANDS.map((_, i) => records.filter((it) => it.band === i).length);
    return {
      records,
      byKey,
      bands,
      median: num(data.median),
      updated: day(data.updated),
      cities: counts(records, (it) => [it.city]),
      cuisines,
      // Places and restaurants are named apart only when some brand has several locations.
      grouped: byKey.size !== records.length,
    };
  }

  // ---- URL -----------------------------------------------------------------

  function readUrl() {
    const p = new URLSearchParams(location.search);
    const has = (list, v) => list.some(([k]) => k === v);
    state.q = (p.get("q") || "").trim().slice(0, MAX_Q);
    state.city = has(guide.cities, p.get("city")) ? p.get("city") : "";
    state.cuisine = has(guide.cuisines, p.get("cuisine")) ? p.get("cuisine") : "";
    state.band = /^[0-4]$/.test(p.get("band") || "") ? p.get("band") : "";
    state.sort = ["price", "name"].includes(p.get("sort")) ? p.get("sort") : "";
  }

  function urlFor(s) {
    const p = new URLSearchParams();
    for (const k of ["q", "city", "cuisine", "band", "sort"]) if (s[k]) p.set(k, s[k]);
    const qs = p.toString();
    return "/" + (qs ? "?" + qs : "");
  }

  function writeUrl() {
    const url = urlFor(state) + location.hash;
    if (url !== location.pathname + location.search + location.hash) history.replaceState(history.state, "", url);
  }

  function saveView(focus) {
    history.replaceState({ shown, open: [...openKeys], scroll: window.scrollY, focus: focus || null }, "", location.href);
  }

  const isFiltered = () => Boolean(state.q || state.city || state.cuisine || state.band);

  // ---- search --------------------------------------------------------------

  function readSearch(data) {
    if (!data || !Array.isArray(data.ids)) throw new Error("bad search reply");
    const matches = new Map();
    const raw = data.matches && typeof data.matches === "object" ? data.matches : {};
    for (const [id, hit] of Object.entries(raw)) {
      if (!hit || !Array.isArray(hit.items)) continue;
      const items = hit.items
        .filter((m) => m && str(m.dish))
        .map((m) => ({
          dish: str(m.dish),
          price: num(m.price) !== null && m.price >= 0 ? m.price : null,
          methods: methods(m.methods),
          channel: channel(m.channel),
          sample: m.kind === "sample",
        }));
      const count = Number.isInteger(hit.count) && hit.count >= items.length ? hit.count : items.length;
      if (items.length) matches.set(id, { count, items });
    }
    return { ids: new Set(data.ids.filter((id) => typeof id === "string")), matches };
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

  // ---- filtering and groups ------------------------------------------------

  const SORTS = {
    "": (a, b) => a.index - b.index,
    price: (a, b) => (a.price === null) - (b.price === null) || (a.price || 0) - (b.price || 0) || a.index - b.index,
    name: (a, b) => byText(a.brand || a.name, b.brand || b.name) || a.index - b.index,
  };

  function locate(found) {
    const b = state.band === "" ? -1 : Number(state.band);
    return guide.records
      .filter((it) =>
        (!found || found.ids.has(it.id)) &&
        (!state.city || it.city === state.city) &&
        (!state.cuisine || it.facets.includes(state.cuisine)) &&
        (b < 0 || it.band === b))
      .sort(SORTS[state.sort]);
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

  function priceTag(it) {
    return it.price !== null
      ? el("span", { class: "price" }, el("span", { class: "vh" }, "Est. per person "), dollars(it.price))
      : el("span", { class: "no-price" }, "no price");
  }

  const muted = (text) => el("span", { class: "muted" }, text);
  const cut = (text) => el("span", { class: "cut" }, text);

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

  function card(it, name) {
    return el("a", { class: "card", href: placeUrl(it.id), "data-id": it.id },
      el("div", { class: "card-top" }, el("span", { class: "city" }, it.city), note(it)),
      el("div", { class: "card-main" }, el("span", { class: "card-name" }, name), priceTag(it)),
      el("div", { class: "cuisine" }, it.cuisine),
      el("div", { class: "facts" },
        el("span", { class: "fact-label" }, "Dish"), it.food ? cut(it.food) : muted("not listed"),
        el("span", { class: "fact-label" }, "Hours"), listedCard(it.listed),
        el("span", { class: "fact-label" }, "Street"), cut(it.street)));
  }

  function tableRow(it, name) {
    return el("a", { class: "trow", href: placeUrl(it.id), "data-id": it.id },
      el("div", { class: "col-place" },
        el("div", { class: "card-name" }, name),
        el("div", { class: "cuisine" }, it.cuisine),
        el("div", { class: "facts" }, el("span", { class: "fact-label" }, "Dish"), it.food ? cut(it.food) : muted("not listed"))),
      el("div", { class: "col-where" },
        el("span", { class: "where-city" }, it.city),
        el("span", { class: "where-street" }, it.street),
        note(it, "where-note")),
      el("div", { class: "col-listed" }, listedCell(it.listed)),
      el("div", { class: "col-price" }, priceTag(it)));
  }

  // Menu items that matched the query, each with its own item price, stated methods and source kind.
  function matchList(hit) {
    const more = hit.count - hit.items.length;
    return el("div", { class: "extra-block" },
      el("p", { class: "extra-label" }, plural(hit.count, "matching menu item")),
      el("ul", { class: "matches" },
        hit.items.map((m) => el("li", null,
          el("span", { class: "match-dish" }, m.dish),
          el("span", { class: "match-facts" },
            [m.price !== null ? money(m.price) : "price unknown", cap(m.methods.join(" and ")),
              m.sample ? "Earlier sample" : CHANNEL[m.channel]]
              .filter(Boolean).map((t) => el("span", null, t)))))),
      more > 0 && el("p", { class: "extra-more" }, plural(more, "more matching item")));
  }

  function branchList(members, rep, total, found) {
    const filtered = members.length !== total;
    return el("details", { class: "extra-block branches", "data-key": rep.key, open: openKeys.has(rep.key) },
      el("summary", null, filtered ? `${int(members.length)} of ${int(total)} locations match` : plural(total, "location")),
      el("ul", { class: "branch-list" }, members.map((b) => {
        const hit = found && found.matches.get(b.id);
        return el("li", null,
          el("a", { class: "branch-link", href: placeUrl(b.id), "data-id": b.id }, [b.street, b.city].filter(Boolean).join(", ") || b.name),
          el("span", { class: "branch-facts" },
            [b.price !== null ? dollars(b.price) : "no price", hit && plural(hit.count, "matching item"), b === rep && "Shown above"]
              .filter(Boolean).map((t) => el("span", null, t))));
      })));
  }

  // One row per restaurant. The representative is the first branch with matching menu items, else the first sorted one.
  function entry(members, found, wide) {
    const hitOf = (b) => (found && found.matches.get(b.id)) || null;
    const rep = members.find(hitOf) || members[0];
    const total = guide.byKey.get(rep.key).length;
    const name = members.length > 1 ? rep.brand : rep.name;
    const hit = hitOf(rep);
    const extras = [
      hit && matchList(hit),
      members.length > 1 && branchList(members, rep, total, found),
      members.length === 1 && total > 1 && el("p", { class: "extra-block extra-label" }, `1 of ${int(total)} locations matches`),
    ].filter(Boolean);
    return el("li", { class: "entry", "data-key": rep.key },
      wide ? tableRow(rep, name) : card(rep, name),
      extras.length > 0 && el("div", { class: "extra" }, extras));
  }

  // ---- chart and filters ---------------------------------------------------

  function buildBands() {
    const max = Math.max(1, ...guide.bands);
    const unit = guide.grouped ? "location" : "place";
    // Desktop prints "places" under a count only when every location is its own place.
    ui.bands.classList.toggle("bands-grouped", guide.grouped);
    ui.bands.replaceChildren(...guide.bands.map((n, i) => {
      const pct = n ? Math.max(4, (n / max) * 100) : 0;
      return el("button", { type: "button", class: i === NO_PRICE ? "band band-none" : "band", "data-band": String(i),
        "aria-pressed": "false", "aria-label": `${BANDS[i][1]}, ${plural(n, unit)}` },
      svg("svg", { class: "band-bar", "aria-hidden": "true", focusable: "false" },
        svg("rect", { x: "0", y: (100 - pct).toFixed(2) + "%", width: "100%", height: "100%", rx: "3" })),
      el("span", { class: "band-label" }, BANDS[i][0]),
      el("span", { class: "band-count" },
        el("span", { class: "band-n" }, int(n)), el("span", { class: "band-unit" }, n === 1 ? " place" : " places")));
    }));
  }

  function fillSelect(select, list) {
    select.append(...list.map(([v, n]) => el("option", { value: v }, `${v} (${int(n)})`)));
  }

  function facetRows(kind, list, all) {
    const selected = state[kind];
    const top = expanded[kind] ? list : list.slice(0, TOP[kind]);
    const rows = selected && !top.some(([v]) => v === selected) ? [...top, list.find(([v]) => v === selected)] : top;
    const item = (value, label, n) => el("li", null,
      el("a", { href: urlFor({ ...state, [kind]: value }), "data-kind": kind, "data-value": value, "aria-current": selected === value ? "true" : null },
        el("span", { class: "facet-name" }, label), el("span", { class: "facet-n" }, int(n))));
    const listEl = kind === "city" ? ui.cityList : ui.cuisineList;
    listEl.replaceChildren(item("", all, guide.byKey.size), ...rows.map(([v, n]) => item(v, v, n)));
    const btn = kind === "city" ? ui.cityMore : ui.cuisineMore;
    const rest = list.length - TOP[kind];
    btn.hidden = rest <= 0;
    btn.setAttribute("aria-expanded", String(expanded[kind]));
    btn.replaceChildren(expanded[kind] ? `Fewer ${kind === "city" ? "cities" : "cuisines"}` : `${int(rest)} more ${kind === "city" ? (rest === 1 ? "city" : "cities") : (rest === 1 ? "cuisine" : "cuisines")}`, chevron());
  }

  function syncControls() {
    if (document.activeElement !== ui.q) ui.q.value = state.q;
    ui.city.value = state.city;
    ui.cuisine.value = state.cuisine;
    ui.sort.value = state.sort;
    for (const b of ui.bands.children) b.setAttribute("aria-pressed", String(b.dataset.band === state.band));
    facetRows("city", guide.cities, "All cities");
    facetRows("cuisine", guide.cuisines, "All cuisines");
    const chips = [
      state.q && ["q", `“${state.q}”`],
      state.band && ["band", BANDS[Number(state.band)][1]],
      state.city && ["city", state.city],
      state.cuisine && ["cuisine", state.cuisine],
    ].filter(Boolean);
    ui.activeList.replaceChildren(...chips.map(([k, label]) => el("li", null,
      el("button", { type: "button", class: "active-chip", "data-clear": k, "aria-label": "Remove " + label },
        label,
        svg("svg", { class: "x", "aria-hidden": "true", viewBox: "0 0 10 10", focusable: "false" },
          svg("path", { d: "M2 2l6 6M8 2l-6 6", fill: "none", stroke: "currentColor", "stroke-width": "1.5", "stroke-linecap": "round" }))))));
    ui.active.hidden = !chips.length;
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

  function render() {
    if (!guide) return;
    syncControls();
    const q = state.q;
    const found = q ? searches.get(q) : null;
    if (q && !found) {
      if (failed === q) {
        busy(false);
        ui.list.replaceChildren();
        ui.paging.hidden = true;
        ui.count.textContent = "Search unavailable";
        showNotice("Search could not load.", "retry", "Try again");
      } else {
        // Earlier rows stay dimmed and inert until this query's reply arrives.
        search(q);
        busy(true);
        ui.notice.hidden = true;
        ui.count.textContent = "Searching…";
      }
      return;
    }
    busy(false);
    const wide = WIDE.matches;
    const groups = group(locate(found));
    const visible = groups.slice(0, shown);
    ui.list.classList.toggle("is-table", wide);
    ui.list.replaceChildren(...visible.map((g) => entry(g, found, wide)));
    ui.count.textContent = plural(groups.length, guide.grouped ? "restaurant" : "place");
    if (groups.length) ui.notice.hidden = true;
    else showNotice(q ? "No places match this search and these filters." : "No places match these filters.", "clear", "Clear filters");
    ui.paging.hidden = !groups.length;
    ui.more.hidden = visible.length >= groups.length;
    ui.more.textContent = `Show ${Math.min(PAGE, groups.length - visible.length)} more`;
    ui.position.textContent = `1–${int(visible.length)} of ${int(groups.length)}`;
    if (restore) {
      const st = restore;
      restore = null;
      if (typeof st.scroll === "number") window.scrollTo({ top: st.scroll, behavior: "instant" });
      else if (location.hash.length > 1) document.querySelector(":target")?.scrollIntoView();
      const a = st.focus && [...ui.list.querySelectorAll("a[data-id]")].find((x) => x.dataset.id === st.focus);
      if (a) a.focus({ preventScroll: true });
    }
  }

  // A query still waiting on its debounce counts as typed.
  function takeTyped() {
    if (timer) state.q = ui.q.value.trim().slice(0, MAX_Q);
    clearTimeout(timer);
    timer = 0;
  }

  // A filter change starts again from the first page.
  function changed() {
    takeTyped();
    shown = PAGE;
    openKeys = new Set();
    restore = null;
    failed = "";
    if (!state.q) cancelSearch();
    writeUrl();
    render();
  }

  // ---- events --------------------------------------------------------------

  const plainClick = (e) => e.button === 0 && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;

  function clearAll() {
    Object.assign(state, { q: "", city: "", cuisine: "", band: "" });
    ui.q.value = "";
    changed();
    ui.q.focus();
  }

  // The notice button clears filters, retries a failed search or reloads the guide.
  function onNotice() {
    const action = ui.noticeAction.dataset.action;
    if (action === "reload") return start();
    if (!guide) return;
    if (action === "clear") return clearAll();
    failed = "";
    render();
  }

  function wire() {
    // The typed query is state at once, so any other control acting before the debounce keeps it.
    // Only the URL write, search and render wait.
    ui.q.addEventListener("input", () => {
      state.q = ui.q.value.trim().slice(0, MAX_Q);
      clearTimeout(timer);
      timer = setTimeout(changed, DEBOUNCE);
    });
    ui.form.addEventListener("submit", (e) => {
      e.preventDefault();
      state.q = ui.q.value.trim().slice(0, MAX_Q);
      changed();
    });
    for (const k of ["city", "cuisine", "sort"]) {
      ui[k].addEventListener("change", () => {
        state[k] = ui[k].value;
        changed();
      });
    }
    ui.bands.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-band]");
      if (!b) return;
      state.band = state.band === b.dataset.band ? "" : b.dataset.band;
      changed();
    });
    for (const nav of [ui.cityList, ui.cuisineList]) {
      nav.addEventListener("click", (e) => {
        const a = e.target.closest("a[data-kind]");
        if (!a || !plainClick(e)) return;
        e.preventDefault();
        const { kind, value } = a.dataset;
        state[kind] = state[kind] === value ? "" : value;
        changed();
        const again = [...nav.querySelectorAll("a[data-kind]")].find((x) => x.dataset.value === value);
        if (again) again.focus();
      });
    }
    for (const [kind, btn] of [["city", ui.cityMore], ["cuisine", ui.cuisineMore]]) {
      btn.addEventListener("click", () => {
        expanded[kind] = !expanded[kind];
        syncControls();
      });
    }
    ui.activeList.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-clear]");
      if (!b) return;
      state[b.dataset.clear] = "";
      if (b.dataset.clear === "q") ui.q.value = "";
      changed();
      ui.q.focus();
    });
    ui.clear.addEventListener("click", clearAll);
    ui.more.addEventListener("click", () => {
      const before = shown;
      shown += PAGE;
      render();
      const next = ui.list.children[before];
      if (next) next.querySelector("a").focus();
    });
    // Remember the shown rows, open branch lists and scroll so the back button returns here.
    ui.list.addEventListener("click", (e) => {
      const a = e.target.closest("a[data-id]");
      if (!a) return;
      if (timer) {
        takeTyped();
        writeUrl();
      }
      saveView(a.dataset.id);
    });
    window.addEventListener("pagehide", () => {
      if (guide) saveView(history.state && history.state.focus);
    });
    // toggle does not bubble, so listen in the capture phase.
    ui.list.addEventListener("toggle", (e) => {
      const d = e.target;
      if (!d.matches || !d.matches("details.branches")) return;
      if (d.open) openKeys.add(d.dataset.key);
      else openKeys.delete(d.dataset.key);
    }, true);
    WIDE.addEventListener("change", render);
    // Back or forward to an entry with other filters reads them from its URL.
    // A hash-only step with the same filters keeps the shown rows and open branch lists.
    window.addEventListener("popstate", () => {
      const before = urlFor(state);
      readUrl();
      if (urlFor(state) === before) return;
      ui.q.value = state.q;
      changed();
    });
  }

  // Links to /#about and /#agents open their panel in place, keeping the filters.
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

  async function start() {
    if (loading || guide) return;
    loading = true;
    ui.notice.hidden = true;
    ui.count.textContent = "Loading…";
    ui.summary.textContent = "Loading the guide…";
    try {
      const res = await fetch("/api/guide", { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(String(res.status));
      guide = load(await res.json());
    } catch {
      loading = false;
      ui.summary.textContent = "The guide could not load.";
      ui.count.textContent = "Not loaded";
      showNotice("The guide could not load.", "reload", "Try again");
      return;
    }
    const n = guide.records.length;
    ui.summary.textContent = `${plural(n, guide.grouped ? "location" : "place")} across the Rio Grande Valley` +
      (guide.updated ? ` · Updated ${fmtDate(guide.updated)}` : "");
    ui.median.textContent = guide.median !== null ? "median $" + guide.median.toFixed(2) : "";
    buildBands();
    fillSelect(ui.city, guide.cities);
    fillSelect(ui.cuisine, guide.cuisines);
    readUrl();
    const st = history.state || {};
    shown = Number.isInteger(st.shown) && st.shown > 0 ? st.shown : PAGE;
    openKeys = new Set(Array.isArray(st.open) ? st.open.filter((k) => typeof k === "string") : []);
    restore = st;
    writeUrl();
    wire();
    // The page ships these disabled, so nothing typed or picked before the guide loads is lost.
    for (const k of ["q", "city", "cuisine", "sort"]) ui[k].disabled = false;
    render();
  }

  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  ui.noticeAction.addEventListener("click", onNotice);
  wireHashLinks();
  wireCopy();
  start();
})();
