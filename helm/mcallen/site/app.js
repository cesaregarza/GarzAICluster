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
  let shown = PAGE;
  let rendered = "";
  let timer = 0; // pending search-box filter
  let listCtx = null; // last list URL and its scroll state, kept across in-page anchor jumps

  // ---- helpers -------------------------------------------------------------

  const str = (v) => (typeof v === "string" ? v.trim() : "");
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const day = (v) => (typeof v === "string" && /^\d{4}-\d{2}-\d{2}$/.test(v) ? v : "");
  const fold = (v) => String(v).normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();
  const tokens = (q) => fold(q).split(/[^\p{L}\p{N}]+/u).filter(Boolean).slice(0, 12);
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
    const it = {
      id: typeof r.id === "string" ? r.id : "",
      name: str(r.name) || "Unnamed place",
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
      sources,
    };
    const c = fold(it.cuisine).replace(/latin american/g, "latinamerican");
    it.facets = FACETS.filter(([, re]) => re.test(c)).map(([name]) => name);
    if (!it.facets.length) it.facets.push(OTHER);
    it.hay = fold([it.name, it.street, it.city, it.cuisine, it.description, it.food, ...menu.map((m) => m.dish)].join(" "));
    it.mcallen = fold(it.city) === "mcallen";
    return it;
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

  function counts(key) {
    const m = new Map();
    for (const it of items) for (const v of [].concat(it[key])) if (v) m.set(v, (m.get(v) || 0) + 1);
    return m;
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

  function matches() {
    const t = tokens(ui.q.value);
    const city = ui.city.value;
    const cuisine = ui.cuisine.value;
    const max = Number(ui.price.value) || 0;
    const act = ui.activity.value;
    return items
      .filter((it) =>
        (!city || it.city === city) &&
        (!cuisine || it.facets.includes(cuisine)) &&
        (!max || (it.price !== null && it.price <= max)) &&
        (!act || it.activity === act) &&
        t.every((w) => it.hay.includes(w)))
      .sort(SORTS[ui.sort.value] || best);
  }

  function entry(it) {
    const facts = [];
    if (it.activity === "recent") {
      facts.push(el("span", { class: "stamp stamp-recent" }, "Recent service"));
      facts.push(el("span", null, it.service ? "Evidence dated " + fmtDate(it.service) : "No exact evidence date"));
    } else {
      facts.push(el("span", { class: `stamp stamp-${it.activity}` }, ACTIVITY[it.activity][0]));
    }
    if (it.menu.length) facts.push(el("span", null, plural(it.menu.length, "sample menu price")));
    return el("li", { class: "entry" },
      el("article", null,
        el("div", { class: "entry-body" },
          el("h2", { class: "entry-name" }, el("a", { href: placeUrl(it.id), class: "entry-link", "data-id": it.id }, it.name)),
          el("p", { class: "entry-meta" }, dots([it.cuisine, it.city, it.street])),
          (it.food || it.description) && el("p", { class: "entry-food" }, it.food || it.description),
          el("p", { class: "entry-facts" }, facts)),
        el("p", { class: "entry-price" },
          it.price !== null
            ? [el("span", { class: "visually-hidden" }, "Estimated meal per person about "), money(it.price)]
            : el("span", { class: "entry-noprice" }, "No price"))));
  }

  function renderList() {
    const list = matches();
    const visible = list.slice(0, shown);
    ui.results.replaceChildren(...visible.map(entry));
    ui.count.textContent = isFiltered()
      ? `${int(list.length)} of ${plural(items.length, "place")}`
      : plural(items.length, "place") + (ui.sort.value ? "" : ", best evidence first");
    ui.clear.hidden = !isFiltered() && !ui.sort.value;
    ui.empty.hidden = list.length > 0;
    const left = list.length - visible.length;
    ui.more.hidden = left <= 0;
    ui.more.textContent = `Show ${Math.min(PAGE, left)} more of ${int(left)}`;
    for (const chip of ui.chips.children) chip.setAttribute("aria-pressed", String(chip.dataset.cuisine === ui.cuisine.value));
  }

  const onDetail = () => location.pathname.startsWith("/place/");

  function onFilter() {
    clearTimeout(timer);
    timer = 0;
    if (onDetail()) return;
    shown = PAGE;
    writeUrl();
    renderList();
  }

  function showList() {
    readUrl();
    const st = history.state || {};
    shown = Number.isInteger(st.shown) && st.shown > 0 ? st.shown : PAGE;
    ui.detailView.hidden = true;
    ui.listView.hidden = false;
    document.title = TITLE;
    renderList();
    if (typeof st.scroll === "number") window.scrollTo({ top: st.scroll, behavior: "instant" });
    if (st.focus) {
      const a = [...ui.results.querySelectorAll("a.entry-link")].find((x) => x.dataset.id === st.focus);
      if (a) a.focus({ preventScroll: true });
    }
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
            : el("strong", null, "No price found")),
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
    if (it.menu.length) {
      out.push(el("section", { class: "detail-block" },
        el("h2", null, "Sample menu prices"),
        el("table", { class: "menu" },
          el("caption", { class: "visually-hidden" }, "Dishes and prices listed in sources"),
          el("tbody", null, it.menu.map((m) =>
            el("tr", null, el("th", { scope: "row" }, m.dish), el("td", null, m.price !== null ? money(m.price) : "")))))
        , el("p", { class: "fine" }, "Single items as shown in sources, before tax. They are separate from the meal estimate above and can change.")));
    }
    if (it.sources.length) {
      out.push(el("section", { class: "detail-block" },
        el("h2", null, "Sources"),
        el("ol", { class: "sources" }, it.sources.map((s) => {
          const host = new URL(s.url).hostname.replace(/^www\./, "");
          return el("li", null, el("a", { href: s.url, rel: "noopener noreferrer" }, s.label || host), s.label && el("span", { class: "host" }, host));
        }))));
    }
    return out;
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

  function openPlace(id) {
    // A query typed just before the click is still waiting on its timer. Save it to the list URL first.
    if (timer) {
      clearTimeout(timer);
      timer = 0;
      shown = PAGE;
      writeUrl();
    }
    const state = { ...(history.state || {}), scroll: window.scrollY, shown, focus: id };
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
      const a = e.target.closest("a.entry-link");
      if (!a || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      openPlace(a.dataset.id);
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
    const out = $("tally");
    out.replaceChildren(...dots([
      plural(items.length, "place"),
      `${int(recent)} with recent dated evidence`,
      `${int(priced)} with sample menu prices`,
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
