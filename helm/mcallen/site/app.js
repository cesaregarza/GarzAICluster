"use strict";
// Valley Table. Every string from data.json reaches the page through
// textContent or setAttribute, and outbound links must be https.
(() => {
  const PAGE = 20;
  const TITLE = document.title;
  const MAPS = "https://www.google.com/maps/search/?api=1&query=";
  const FILTERS = ["q", "city", "cuisine", "price", "activity", "sort"];
  const RANK = { recent: 0, indirect: 1, unknown: 2 };
  const ACTIVITY = {
    recent: ["Recent service", "Dated evidence of service, including drinks, takeaway or delivery, in the 90 days before the listed check."],
    indirect: ["Indirect signs", "Menus, listings or dated reports suggest it is operating without showing service in the 90 days before the check."],
    unknown: ["Unconfirmed", "No recent evidence either way. Call before you go."],
  };
  const BASIS = {
    restaurant: "Estimated from the restaurant's own prices.",
    pickup: "Estimated from pickup menu prices.",
    delivery: "Estimated from delivery app prices, which often run higher than ordering at the counter.",
    photo: "Estimated from a photo of the menu.",
    listing: "Estimated from a public listing.",
    local: "Estimated from typical prices at comparable places nearby.",
  };
  const METHODS = new Set(["fried", "grilled", "smoked", "baked", "roasted", "steamed", "boiled", "raw"]);
  const CHANNEL = {
    restaurant: "Restaurant menu",
    pickup: "Pickup menu",
    delivery: "Delivery app",
    listing: "Public listing",
  };
  const SEARCH_CACHE = 40;
  // Broad browsing facets matched against the folded cuisine description. A place can sit in several.
  const FACETS = [
    ["Mexican", /mexic|tex.?mex|taco|taquer|tortill|torta|gordita|elote|antojito|barbacoa|birria|botanero|poblano|veracruz|monterrey|pan dulce/],
    ["Seafood", /seafood|cevich|fish|oyster/],
    ["Barbecue", /barbecue|bbq/],
    ["American", /\bamerican|burger|hot dog|diner|wings|steak|\bdeli\b|sandwich|bar food|country cooking/],
    ["Breakfast and brunch", /breakfast|brunch/],
    ["Cafes and bakeries", /\bcafe|coffee|bakery|pan dulce|pastr|espresso|boba/],
    ["Pizza and Italian", /pizz|italian/],
    ["Asian", /asian|chinese|japanese|korean|vietnam|\bthai\b|filipino|sushi|teppanyaki|hibachi|robata|nikkei|poke|hawaiian/],
    ["Middle Eastern and Mediterranean", /mediterr|middle eastern|\barab|palestin|lebanese|persian/],
    ["Indian", /indian|pakistan/],
    ["Latin American and Caribbean", /latin|salvador|pupusa|argentin|peruv|jamaica|caribbean/],
    ["Vegan and healthy", /vegan|plant-based|healthy|meal prep|salad/],
    ["Food trucks and stands", /truck|\bstand\b|stall|food-court/],
    ["Bars and brewpubs", /\bbar and|sports bar|brewpub|taproom|cantina|cocktail|tavern|bar food/],
  ];
  const OTHER = "Other";

  const $ = (id) => document.getElementById(id);
  const ui = {
    q: $("q"), city: $("city"), cuisine: $("cuisine"), price: $("price"),
    activity: $("activity"), sort: $("sort"), form: $("filters"), chips: $("chips"),
    count: $("count"), clear: $("clear"), results: $("results"), empty: $("empty"),
    more: $("more"), listView: $("list-view"), detailView: $("detail-view"),
    detail: $("detail"), back: $("back"),
  };

  let items = [];
  const byId = new Map();
  const byKey = new Map(); // group key -> every branch in the guide
  let openKeys = new Set(); // location lists the reader has expanded
  let shown = PAGE;
  let rendered = "";
  let timer = 0; // pending search-box filter
  let listCtx = null; // last list URL and its scroll state, kept across in-page anchor jumps
  // Query matching runs on the server (/api/search), the same matcher MCP uses.
  const searches = new Map(); // query -> { ids: Set, matches: Map }
  let inflight = null; // { q, ctrl }
  let failed = ""; // query whose last request failed, retried on the next edit or submit
  let restore = null; // scroll and focus to apply once a pending search arrives

  // ---- helpers -------------------------------------------------------------

  const str = (v) => (typeof v === "string" ? v.trim() : "");
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const menuPrice = (v) => (num(v) !== null && v >= 0 ? v : null);
  const day = (v) => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : "");
  const fold = (v) => String(v).normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
  const dishKey = (v) => fold(v).split(/[^\p{L}\p{N}_]+/u).filter(Boolean).join(" ");
  // Stated cooking methods, known values only, each once. Empty when unknown.
  const methods = (v) => (Array.isArray(v) ? [...new Set(v.filter((m) => METHODS.has(m)))] : []);
  const channel = (v) => (Object.hasOwn(CHANNEL, v) ? v : null);
  const hostOf = (u) => new URL(u).hostname.replace(/^www\./, "");
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const int = (n) => n.toLocaleString("en-US");
  const plural = (n, word) => `${int(n)} ${word}${n === 1 ? "" : "s"}`;
  const money = (v) => "$" + (Number.isInteger(v) ? String(v) : v.toFixed(2));
  const placeUrl = (id) => "/place/" + encodeURIComponent(id);

  function fmtDate(d) {
    if (!d) return "";
    const [y, m, dd] = d.split("-").map(Number);
    return new Date(Date.UTC(y, m - 1, dd)).toLocaleDateString("en-US", {
      month: "short", day: "numeric", year: "numeric", timeZone: "UTC",
    });
  }

  function safeUrl(u) {
    if (typeof u !== "string") return null;
    try {
      const x = new URL(u);
      return x.protocol === "https:" && x.hostname ? x.href : null;
    } catch {
      return null;
    }
  }

  function el(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v === true ? "" : String(v));
    }
    node.append(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false && k !== ""));
    return node;
  }

  const dots = (parts, cls) => parts.filter(Boolean).map((p) => el("span", { class: cls || null }, p));

  // ---- data ----------------------------------------------------------------

  function normalize(r) {
    const menu = (Array.isArray(r.menu) ? r.menu : [])
      .filter((m) => m && str(m.dish))
      .map((m) => ({ dish: str(m.dish), price: num(m.price) }));
    const sources = (Array.isArray(r.sources) ? r.sources : [])
      .map((s) => ({ label: str(s && s.label), url: safeUrl(s && s.url) }))
      .filter((s) => s.url);
    // Checked menu groups. A group without an https source is dropped, as on the server.
    const menus = (Array.isArray(r.menus) ? r.menus : [])
      .filter((g) => g && typeof g === "object" && safeUrl(g.source))
      .map((g) => ({
        source: safeUrl(g.source),
        checked: day(g.checked),
        channel: channel(g.channel),
        items: (Array.isArray(g.items) ? g.items : [])
          .filter((m) => m && str(m.dish))
          .map((m) => ({ dish: str(m.dish), price: menuPrice(m.price), methods: methods(m.methods) })),
      }));
    const inMenus = new Set(menus.flatMap((g) => g.items.map((m) => dishKey(m.dish))));
    const it = {
      id: typeof r.id === "string" ? r.id : "",
      name: str(r.name) || "Unnamed place",
      // Optional and set only on confirmed multi-location records. Matched exactly, never inferred.
      brand: str(r.brand),
      street: str(r.street),
      city: str(r.city),
      cuisine: str(r.cuisine),
      checked: day(r.checked),
      activity: Object.hasOwn(RANK, r.activity) ? r.activity : "unknown",
      service: day(r.serviceDate),
      description: str(r.description),
      food: str(r.food),
      hours: str(r.hours),
      price: num(r.price),
      basis: str(r.priceBasis),
      menu,
      menus,
      menuItems: menus.reduce((n, g) => n + g.items.length, 0),
      // Older samples not repeated in a checked menu group.
      samples: menu.filter((m) => !inMenus.has(dishKey(m.dish))),
      sources,
    };
    const c = fold(it.cuisine).replace(/latin american/g, "latinamerican");
    it.facets = FACETS.filter(([, re]) => re.test(c)).map(([name]) => name);
    if (!it.facets.length) it.facets.push(OTHER);
    it.mcallen = fold(it.city) === "mcallen";
    it.key = it.brand ? "b:" + it.brand : "i:" + it.id;
    return it;
  }

  const address = (it) => [it.street, it.city].filter(Boolean).join(", ") || it.name;
  // Restaurants and locations, named apart only when some brand has several locations.
  const places = (r, l) => (r === l ? plural(l, "place") : `${plural(r, "restaurant")} at ${plural(l, "location")}`);

  // Sorted branches into groups by brand in first-appearance order, so a group sits where its best branch does.
  function group(list) {
    const out = new Map();
    for (const it of list) {
      const g = out.get(it.key);
      if (g) g.push(it);
      else out.set(it.key, [it]);
    }
    return [...out.values()];
  }

  const desc = (a, b) => (a === b ? 0 : a < b ? 1 : -1);
  const byName = (a, b) => a.name.localeCompare(b.name, "en", { sensitivity: "base" });
  const best = (a, b) =>
    RANK[a.activity] - RANK[b.activity] ||
    (b.menu.length > 0) - (a.menu.length > 0) ||
    b.mcallen - a.mcallen ||
    desc(a.service, b.service) ||
    byName(a, b);
  const SORTS = {
    "": best,
    price: (a, b) => (a.price === null) - (b.price === null) || (a.price || 0) - (b.price || 0) || best(a, b),
    checked: (a, b) => desc(a.checked, b.checked) || best(a, b),
    name: byName,
  };

  // Restaurants per value, so each number equals the rows that choice shows.
  function counts(key) {
    const m = new Map();
    for (const it of items) for (const v of [].concat(it[key])) if (v) m.set(v, (m.get(v) || new Set()).add(it.key));
    return new Map([...m].map(([v, keys]) => [v, keys.size]));
  }

  // `first` sorts to the top and `last` to the bottom, the rest alphabetically.
  function fillSelect(select, map, first, last) {
    const pin = (k) => (k === first ? -1 : k === last ? 1 : 0);
    const keys = [...map.keys()].sort((a, b) => pin(a) - pin(b) || a.localeCompare(b));
    select.append(...keys.map((k) => el("option", { value: k }, `${k} (${map.get(k)})`)));
  }

  function buildChips(map) {
    const top = [...map.entries()].filter(([name]) => name !== OTHER).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 10);
    ui.chips.replaceChildren(...top.map(([name, n]) =>
      el("button", { type: "button", class: "chip", "data-cuisine": name, "aria-pressed": "false" }, name, el("span", { class: "chip-n" }, String(n)))));
    ui.chips.hidden = top.length < 2;
  }

  // ---- list ----------------------------------------------------------------

  function readUrl() {
    const p = new URLSearchParams(location.search);
    for (const k of FILTERS) {
      const v = p.get(k) || "";
      const field = ui[k];
      if (field.tagName === "SELECT") field.value = [...field.options].some((o) => o.value === v) ? v : "";
      else field.value = v.slice(0, 120);
    }
    // The selects sit behind a disclosure on phones. Open it on wide screens or when one is set.
    if (FILTERS.slice(1).some((k) => ui[k].value) || window.matchMedia("(min-width: 46rem)").matches) {
      $("more-filters").open = true;
    }
  }

  function writeUrl() {
    const p = new URLSearchParams();
    for (const k of FILTERS) if (ui[k].value.trim()) p.set(k, ui[k].value.trim());
    const qs = p.toString();
    history.replaceState(history.state, "", "/" + (qs ? "?" + qs : "") + location.hash);
    rendered = here();
  }

  const isFiltered = () => FILTERS.some((k) => k !== "sort" && ui[k].value.trim());

  // ---- search ----------------------------------------------------------------

  const queryText = () => ui.q.value.trim();

  function readSearch(data) {
    if (!data || !Array.isArray(data.ids)) throw new Error("bad search reply");
    const matches = new Map();
    const raw = data.matches && typeof data.matches === "object" ? data.matches : {};
    for (const [id, hit] of Object.entries(raw)) {
      if (!hit || !Array.isArray(hit.items)) continue;
      const list = hit.items
        .filter((m) => m && str(m.dish))
        .map((m) => ({
          dish: str(m.dish),
          price: menuPrice(m.price),
          methods: methods(m.methods),
          channel: channel(m.channel),
          checked: day(m.checked),
          sample: m.kind === "sample",
        }));
      const count = Number.isInteger(hit.count) && hit.count >= list.length ? hit.count : list.length;
      if (list.length) matches.set(id, { count, items: list });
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
        // A newer query, a clear or a place page replaces this job. Only the current one renders.
        if (inflight !== job) return;
        inflight = null;
        if (!onDetail() && queryText() === q) renderList();
      });
  }

  function cancelSearch() {
    if (inflight) inflight.ctrl.abort();
    inflight = null;
  }

  function matches(found) {
    const city = ui.city.value;
    const cuisine = ui.cuisine.value;
    const max = Number(ui.price.value) || 0;
    const act = ui.activity.value;
    return items
      .filter((it) =>
        (!found || found.ids.has(it.id)) &&
        (!city || it.city === city) &&
        (!cuisine || it.facets.includes(cuisine)) &&
        (!max || (it.price !== null && it.price <= max)) &&
        (!act || it.activity === act))
      .sort(SORTS[ui.sort.value] || best);
  }

  // Menu items that matched the query, each with its own item price and stated methods.
  function matchList(hit) {
    const more = hit.count - hit.items.length;
    return el("ul", { class: "entry-matches", "aria-label": "Matching menu items" },
      hit.items.map((m) => el("li", null,
        el("span", { class: "match-dish" }, m.dish),
        dots([
          cap(m.methods.join(" and ")),
          m.price !== null ? money(m.price) + " item" : "No item price",
          m.sample ? "Earlier sample" : CHANNEL[m.channel],
          m.checked && "Checked " + fmtDate(m.checked),
        ], "match-fact"))),
      more > 0 && el("li", { class: "match-more" }, plural(more, "more matching item")));
  }

  // One row per restaurant. The representative is the first branch with matching menu items, else the best sorted one.
  function entry(members, found) {
    const hitOf = (b) => (found && found.matches.get(b.id)) || null;
    const it = members.find(hitOf) || members[0];
    const total = (byKey.get(it.key) || members).length;
    const row = card(it, hitOf(it), members.length > 1 ? it.brand : it.name,
      members.length === 1 && total > 1 && `1 of ${int(total)} locations matches`);
    if (members.length < 2) return row;
    row.append(el("details", { class: "branches", "data-key": it.key, open: openKeys.has(it.key) },
      el("summary", null, members.length === total
        ? plural(total, "location")
        : `${int(members.length)} of ${int(total)} locations match`),
      el("ul", { class: "branch-list" }, members.map((b) => {
        const h = hitOf(b);
        return el("li", null,
          el("a", { href: placeUrl(b.id), class: "branch-link", "data-id": b.id }, address(b)),
          dots([
            b.price !== null ? "About " + money(b.price) + " meal est." : "No meal estimate",
            h && plural(h.count, "matching menu item"),
            b === it && "Shown above",
          ], "branch-fact"));
      }))));
    return row;
  }

  function card(it, hit, name, note) {
    const facts = [];
    if (it.activity === "recent") {
      facts.push(el("span", { class: "stamp stamp-recent" }, "Recent service"));
      facts.push(el("span", null, it.service ? "Evidence dated " + fmtDate(it.service) : "No exact evidence date"));
    } else {
      facts.push(el("span", { class: `stamp stamp-${it.activity}` }, ACTIVITY[it.activity][0]));
    }
    if (it.menuItems) facts.push(el("span", null, plural(it.menuItems, "checked menu item")));
    if (it.menu.length) facts.push(el("span", null, plural(it.menu.length, "sample menu price")));
    if (note) facts.push(el("span", null, note));
    return el("li", { class: "entry" },
      el("article", null,
        el("div", { class: "entry-body" },
          el("h2", { class: "entry-name" }, el("a", { href: placeUrl(it.id), class: "entry-link", "data-id": it.id }, name)),
          el("p", { class: "entry-meta" }, dots([it.cuisine, it.city, it.street])),
          (it.food || it.description) && el("p", { class: "entry-food" }, it.food || it.description),
          hit && matchList(hit),
          el("p", { class: "entry-facts" }, facts)),
        el("p", { class: "entry-price" },
          it.price !== null
            ? [el("span", { class: "visually-hidden" }, "Estimated meal per person about "), money(it.price),
              hit && el("span", { class: "price-label", "aria-hidden": "true" }, "Meal est.")]
            : el("span", { class: "entry-noprice" }, "No meal estimate"))));
  }

  function pending(isBusy) {
    ui.results.inert = isBusy;
    ui.results.classList.toggle("is-pending", isBusy);
    if (isBusy) ui.results.setAttribute("aria-busy", "true");
    else ui.results.removeAttribute("aria-busy");
  }

  function renderList() {
    const q = queryText();
    const found = q ? searches.get(q) : null;
    if (q && !found) {
      // Earlier rows stay dimmed and inert until this query's reply arrives.
      if (failed !== q) search(q);
      pending(failed !== q);
      ui.clear.hidden = false;
      if (failed === q) {
        ui.results.replaceChildren();
        ui.more.hidden = true;
        ui.empty.hidden = true;
        ui.count.textContent = "Search could not load. Press Enter to try again.";
      } else {
        ui.count.textContent = "Searching names, places and menus…";
      }
      return;
    }
    pending(false);
    const located = matches(found);
    const list = group(located);
    const visible = list.slice(0, shown);
    ui.results.replaceChildren(...visible.map((g) => entry(g, found)));
    const withDish = found ? list.filter((g) => g.some((it) => found.matches.has(it.id))).length : 0;
    const unit = byKey.size === items.length ? "place" : "restaurant";
    ui.count.textContent = isFiltered()
      ? `${int(list.length)} of ${plural(byKey.size, unit)}` +
        (withDish ? `, ${int(withDish)} with matching menu items` : "") +
        (located.length !== list.length ? `, at ${plural(located.length, "location")}` : "")
      : places(byKey.size, items.length) + (ui.sort.value ? "" : ", best evidence first");
    ui.clear.hidden = !isFiltered() && !ui.sort.value;
    ui.empty.hidden = list.length > 0;
    const left = list.length - visible.length;
    ui.more.hidden = left <= 0;
    ui.more.textContent = `Show ${Math.min(PAGE, left)} more of ${int(left)}`;
    for (const chip of ui.chips.children) chip.setAttribute("aria-pressed", String(chip.dataset.cuisine === ui.cuisine.value));
    if (restore) {
      const st = restore;
      restore = null;
      applyRestore(st);
    }
  }

  const onDetail = () => location.pathname.startsWith("/place/");

  function onFilter() {
    clearTimeout(timer);
    timer = 0;
    if (onDetail()) return;
    shown = PAGE;
    openKeys = new Set();
    restore = null;
    failed = "";
    if (!queryText()) cancelSearch();
    writeUrl();
    renderList();
  }

  function applyRestore(st) {
    if (typeof st.scroll === "number") window.scrollTo({ top: st.scroll, behavior: "instant" });
    if (st.focus) {
      const sel = st.focusBranch ? "a.branch-link" : "a.entry-link";
      const a = [...ui.results.querySelectorAll(sel)].find((x) => x.dataset.id === st.focus);
      if (a) a.focus({ preventScroll: true });
    }
  }

  function showList() {
    readUrl();
    const st = history.state || {};
    shown = Number.isInteger(st.shown) && st.shown > 0 ? st.shown : PAGE;
    openKeys = new Set(Array.isArray(st.open) ? st.open.filter((k) => typeof k === "string") : []);
    ui.detailView.hidden = true;
    ui.listView.hidden = false;
    document.title = TITLE;
    // A query still loading restores scroll and focus when its reply renders.
    restore = st;
    renderList();
  }

  // ---- detail --------------------------------------------------------------

  function fact(term, ...body) {
    return [el("dt", null, term), el("dd", null, body)];
  }

  function detail(it) {
    const addr = [it.street, it.city ? it.city + ", TX" : ""].filter(Boolean).join(", ");
    const maps = MAPS + encodeURIComponent([it.name, it.street, it.city, "TX"].filter(Boolean).join(", "));
    const [label, note] = ACTIVITY[it.activity];
    const out = [
      el("header", { class: "detail-head" },
        el("p", { class: "kicker" }, dots([it.cuisine, it.city])),
        el("h1", { class: "detail-name", tabindex: "-1" }, it.name),
        addr && el("p", { class: "address" }, addr),
        el("a", { class: "maps", href: maps, rel: "noopener noreferrer" }, "Search Google Maps ↗")),
      el("dl", { class: "facts" },
        fact("Meal estimate",
          it.price !== null
            ? [el("strong", { class: "big-price" }, "About " + money(it.price)), el("small", null, "Estimate for one meal per person before tax, tips and fees. " + (BASIS[it.basis] || ""))]
            : el("strong", null, "No meal estimate")),
        fact("Hours", el("strong", null, it.hours || "Not listed"), el("small", null, "As listed in sources. Call to confirm.")),
        fact("Evidence",
          el("span", { class: `stamp stamp-${it.activity}` }, label),
          it.service
            ? el("strong", { class: "after-stamp" }, "Evidence dated " + fmtDate(it.service))
            : it.activity === "recent" && el("strong", { class: "after-stamp" }, "No exact evidence date"),
          el("small", null, note + (it.service
            ? " The evidence date is the date on the report or page, which can be its publication date."
            : it.activity === "recent" ? " Some reports give only a month." : ""))),
        fact("Last checked", el("strong", null, fmtDate(it.checked) || "Not recorded"))),
    ];
    if (it.description) out.push(el("p", { class: "description" }, it.description));
    if (it.food) out.push(el("section", { class: "detail-block" }, el("h2", null, "The food"), el("p", null, it.food)));
    const siblings = (byKey.get(it.key) || []).filter((b) => b !== it);
    if (it.menus.length) out.push(menuGroups(it));
    else {
      // Point to another location's checked menu without copying its dishes or prices here.
      const other = siblings.filter((b) => b.menuItems).sort((a, b) => b.menuItems - a.menuItems)[0];
      if (other) {
        out.push(el("section", { class: "detail-block" },
          el("h2", null, "Menu items"),
          el("p", null, "No menu has been checked at this address. ",
            el("a", { href: placeUrl(other.id), class: "sibling-link", "data-id": other.id },
              `See ${plural(other.menuItems, "checked menu item")} from the ${address(other)} location`),
            "."),
          el("p", { class: "fine" }, "Locations are assumed to share a menu, but items and prices can differ by address.")));
      }
    }
    if (it.samples.length) {
      out.push(el("section", { class: "detail-block" },
        el("h2", null, it.menus.length ? "Earlier sample prices" : "Sample menu prices"),
        el("table", { class: "menu" },
          el("caption", { class: "visually-hidden" }, "Dishes and prices listed in sources"),
          el("tbody", null, it.samples.map((m) =>
            el("tr", null, el("th", { scope: "row" }, m.dish), el("td", null, m.price !== null ? money(m.price) : "")))))
        , el("p", { class: "fine" }, it.menus.length
          ? "Single items from earlier surveys, before tax. They come without a source date or cooking method, are separate from the meal estimate above and can change."
          : "Single items as shown in sources, before tax. They are separate from the meal estimate above and can change.")));
    }
    if (siblings.length) {
      out.push(el("section", { class: "detail-block locations" },
        el("h2", null, `${plural(siblings.length + 1, "location")} of ${it.brand}`),
        el("p", { class: "fine fine-lead" }, "These locations are assumed to share one menu. Prices, hours and evidence on this page belong to this address."),
        el("ul", { class: "branch-list" }, [it, ...siblings].map((b) => el("li", null,
          b === it
            ? el("span", { "aria-current": "page" }, address(b))
            : el("a", { href: placeUrl(b.id), class: "sibling-link", "data-id": b.id }, address(b)),
          dots([
            b === it && "This location",
            b.price !== null ? "About " + money(b.price) + " meal est." : "No meal estimate",
            b.menuItems && plural(b.menuItems, "checked menu item"),
          ], "branch-fact"))))));
    }
    if (it.sources.length) {
      out.push(el("section", { class: "detail-block" },
        el("h2", null, "Sources"),
        el("ol", { class: "sources" }, it.sources.map((s) => {
          const host = hostOf(s.url);
          return el("li", null, el("a", { href: s.url, rel: "noopener noreferrer" }, s.label || host), s.label && el("span", { class: "host" }, host));
        }))));
    }
    return out;
  }

  // Checked menu items, one table per source. Prices and methods appear only where the source gave them.
  function menuGroups(it) {
    return el("section", { class: "detail-block" },
      el("h2", null, "Menu items"),
      el("p", { class: "fine fine-lead" },
        `${plural(it.menuItems, "item")} from ${plural(it.menus.length, "checked source")}. ` +
        "Each list shows what that source had on the day it was checked and may be partial. " +
        "Cooking methods appear only where the source states them, and an item can list more than one. Item prices are single dishes before tax, separate from the meal estimate."),
      it.menus.map((g) => {
        const host = hostOf(g.source);
        return el("div", { class: "menu-group" },
          el("h3", { class: "menu-source" },
            el("a", { href: g.source, rel: "noopener noreferrer" }, host),
            el("span", { class: "menu-source-meta" }, dots([CHANNEL[g.channel], g.checked && "Checked " + fmtDate(g.checked)]))),
          g.channel === "delivery" && el("p", { class: "fine" }, "Delivery app prices often run higher than ordering at the counter."),
          g.items.length
            ? el("table", { class: "menu" },
              el("caption", { class: "visually-hidden" }, "Items listed by " + host),
              el("tbody", null, g.items.map((m) =>
                el("tr", null,
                  el("th", { scope: "row" }, m.dish, m.methods.map((x) => el("span", { class: "method" }, cap(x)))),
                  el("td", null, m.price !== null
                    ? money(m.price)
                    : el("span", { class: "noprice" }, el("span", { class: "visually-hidden" }, "Price "), "Not listed"))))))
            : el("p", { class: "fine" }, "No items recorded from this source."));
      }));
  }

  function showDetail(id) {
    const it = id === null ? undefined : byId.get(id);
    ui.listView.hidden = true;
    ui.detailView.hidden = false;
    ui.detail.replaceChildren(...(it ? detail(it) : [
      el("h1", { class: "detail-name", tabindex: "-1" }, "We could not find that place"),
      el("p", null, "It may not be part of this edition of the guide."),
    ]));
    document.title = (it ? it.name : "Not found") + " · Valley Table";
    window.scrollTo({ top: 0, behavior: "instant" });
    ui.detail.querySelector(".detail-name").focus({ preventScroll: true });
  }

  // ---- routing -------------------------------------------------------------

  const here = () => location.pathname + location.search;

  function route() {
    clearTimeout(timer);
    timer = 0;
    rendered = here();
    const m = location.pathname.match(/^\/place\/([^/]+)\/?$/);
    if (!m) return showList();
    listCtx = (history.state && history.state.list) || null;
    let id = null;
    try {
      id = decodeURIComponent(m[1]);
    } catch {
      id = null;
    }
    showDetail(id);
  }

  function openPlace(id, fromBranch) {
    // A query typed just before the click is still waiting on its timer. Save it to the list URL first.
    if (timer) {
      clearTimeout(timer);
      timer = 0;
      shown = PAGE;
      openKeys = new Set();
      writeUrl();
    }
    const state = { ...(history.state || {}), scroll: window.scrollY, shown, focus: id, focusBranch: !!fromBranch, open: [...openKeys] };
    history.replaceState(state, "");
    history.pushState({ fromList: true, list: { url: here(), state } }, "", placeUrl(id));
    route();
  }

  // ---- events --------------------------------------------------------------

  function wire() {
    ui.q.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(onFilter, 150);
    });
    for (const k of FILTERS.slice(1)) ui[k].addEventListener("change", onFilter);
    ui.form.addEventListener("submit", (e) => {
      e.preventDefault();
      onFilter();
    });
    ui.clear.addEventListener("click", () => {
      for (const k of FILTERS) ui[k].value = "";
      onFilter();
      ui.q.focus();
    });
    ui.chips.addEventListener("click", (e) => {
      const chip = e.target.closest("button.chip");
      if (!chip) return;
      ui.cuisine.value = ui.cuisine.value === chip.dataset.cuisine ? "" : chip.dataset.cuisine;
      onFilter();
    });
    ui.more.addEventListener("click", () => {
      const before = shown;
      shown += PAGE;
      renderList();
      const next = ui.results.children[before];
      if (next) next.querySelector("a").focus();
    });
    ui.results.addEventListener("click", (e) => {
      const a = e.target.closest("a.entry-link, a.branch-link");
      if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      openPlace(a.dataset.id, a.classList.contains("branch-link"));
    });
    // toggle does not bubble, so listen in the capture phase.
    ui.results.addEventListener("toggle", (e) => {
      const d = e.target;
      if (!d.matches || !d.matches("details.branches")) return;
      if (d.open) openKeys.add(d.dataset.key);
      else openKeys.delete(d.dataset.key);
    }, true);
    // Other locations on a place page open in place and keep the way back to the list.
    ui.detail.addEventListener("click", (e) => {
      const a = e.target.closest("a.sibling-link");
      if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      history.pushState(listCtx ? { list: listCtx } : null, "", placeUrl(a.dataset.id));
      route();
    });
    ui.back.addEventListener("click", (e) => {
      e.preventDefault();
      // After an in-page anchor the entry before this one is the same place, so go back only without a hash.
      if (history.state && history.state.fromList && !location.hash) return history.back();
      history.pushState(listCtx ? listCtx.state : null, "", listCtx ? listCtx.url : "/");
      route();
    });
    // In-page anchors (#method, #agents) also fire popstate and leave history.state empty.
    // Only a new path or query re-renders. On a place page the list context is copied onto
    // the anchor's entry so All places still returns to the filtered list, even after a reload.
    window.addEventListener("popstate", () => {
      if (here() !== rendered) return route();
      if (onDetail() && !history.state && listCtx) history.replaceState({ list: listCtx }, "");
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

  function edition(data) {
    const updated = day(data.updated);
    if (updated) $("edition").textContent = `Edition of ${fmtDate(updated)} · Powered by Baton`;
    const r = data.research || {};
    const ok = (n) => Number.isInteger(n) && n >= 0;
    const parts = [];
    if (ok(r.visits)) parts.push(plural(r.visits, "online agent session"));
    if (ok(r.posts)) parts.push(plural(r.posts, "research board post"));
    if (parts.length) {
      const research = $("research");
      research.textContent = `The latest survey counted ${parts.join(" and ")}. This edition also builds on earlier surveys.`;
      research.hidden = false;
    }
  }

  function tally() {
    const recent = items.filter((it) => it.activity === "recent").length;
    const priced = items.filter((it) => it.menu.length).length;
    const menus = items.filter((it) => it.menuItems).length;
    const out = $("tally");
    // These count locations. They say so once some restaurant has several.
    const unit = byKey.size === items.length ? "" : " locations";
    out.replaceChildren(...dots([
      places(byKey.size, items.length),
      `${int(recent)}${unit} with recent dated evidence`,
      `${int(priced)}${unit} with sample menu prices`,
      menus && `${int(menus)}${unit} with checked menu items`,
    ]));
    out.hidden = !items.length;
  }

  async function start() {
    wireCopy();
    let data;
    try {
      const res = await fetch("/api/restaurants", { headers: { Accept: "application/json" } });
      if (!res.ok) throw new Error(String(res.status));
      data = await res.json();
      if (!data || typeof data !== "object") throw new Error("bad data");
    } catch {
      ui.count.textContent = "The guide could not load. Refresh the page to try again.";
      return;
    }
    items = (Array.isArray(data.restaurants) ? data.restaurants : [])
      .filter((r) => r && typeof r === "object")
      .map(normalize)
      .filter((it) => it.id && !byId.has(it.id) && byId.set(it.id, it));
    for (const it of items) byKey.set(it.key, [...(byKey.get(it.key) || []), it]);
    edition(data);
    tally();
    const cuisines = counts("facets");
    fillSelect(ui.city, counts("city"), "McAllen");
    fillSelect(ui.cuisine, cuisines, null, OTHER);
    buildChips(cuisines);
    wire();
    route();
  }

  start();
})();
