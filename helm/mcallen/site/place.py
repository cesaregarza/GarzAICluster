"""Server-rendered place pages for Valley Table.

render(guide, rid, summary) returns one complete HTML page. Every value from
the data is escaped, and every outbound link must be a plain https URL.
Standard library only. Nothing here imports the server.
"""

from __future__ import annotations

import functools
import hashlib
import math
import re
import unicodedata
from datetime import date
from html import escape
from urllib.parse import quote, urlencode, urlsplit

import catalog
import hours

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
MONTH = re.compile(r"^(\d{4})-(\d{2})$")

MAPS = "https://www.google.com/maps/search/?api=1&query="
METHODS = ("fried", "grilled", "smoked", "baked", "roasted", "steamed", "boiled", "raw")
CHANNEL = {
    "restaurant": "Restaurant menu",
    "pickup": "Pickup menu",
    "delivery": "Delivery app",
    "listing": "Public listing",
}
BASIS = {
    "restaurant": "Estimated from the restaurant's own prices.",
    "pickup": "Estimated from pickup menu prices.",
    "delivery": "Estimated from delivery app prices, which often run higher than ordering at the counter.",
    "photo": "Estimated from a photo of the menu.",
    "listing": "Estimated from a public listing.",
    "local": "Estimated from typical prices at comparable places nearby.",
}
BAND_NAMES = ("<$10", "$10–15", "$15–25", "$25+")
BAND_SENTENCE = (
    "{n} of the {t} places with a price come in under $10.",
    "{n} of the {t} places with a price fall in the $10–15 range.",
    "{n} of the {t} places with a price fall in the $15–25 range.",
    "{n} of the {t} places with a price are $25 and over.",
)
# Hosts that list many restaurants. A link there is never a restaurant's own website.
PLATFORMS = (
    "allmenus.com", "apple.com", "beyondmenu.com", "business.site", "chownow.com", "clover.com",
    "doordash.com", "facebook.com", "fb.com", "goo.gl", "google.com", "grubhub.com", "instagram.com",
    "linktr.ee", "mapquest.com", "maskay.com", "menufy.com", "menupix.com", "menuweb.menu",
    "opentable.com", "order.online", "postmates.com", "reddit.com", "restaurantji.com", "resy.com",
    "seamless.com", "sirved.com", "slicelife.com", "square.site", "squareup.com", "tiktok.com",
    "toast.app", "toasttab.com", "tripadvisor.com", "twitter.com", "ubereats.com", "wixsite.com",
    "x.com", "yellowpages.com", "yelp.com", "zmenu.com",
)
# An atmosphere note is one short paraphrase with one or two source pages.
NOTE_MIN, NOTE_MAX = 12, 280
NOTE_SOURCES = 2
# A note source must name a public DNS host. Each label is letters, digits and inner hyphens,
# the last label is never numeric and names reserved for local networks are refused.
HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
HOST_TOP = re.compile(r"[a-z]{2,63}|xn--[a-z0-9-]{1,59}")
LOCAL_ONLY = ("localhost", "local", "localdomain", "internal", "lan", "home.arpa")
# Control, format (bidi and zero width), surrogate and line or paragraph separator characters.
NOTE_REFUSED = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})
# A sample list longer than this shows its first rows and folds the rest. Checked lists never fold.
SHOW_ROWS = 10
FOLD_AFTER = 12
RELATED = 3


# ---- small helpers -------------------------------------------------------------


def esc(value: object) -> str:
    return escape(str(value), quote=True)


def text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def fold(value: object) -> str:
    folded = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(c for c in folded if not unicodedata.combining(c))


def dish_key(value: str) -> str:
    return " ".join(re.findall(r"\w+", fold(value)))


def amount(value: object) -> float | None:
    """A finite, non-negative number, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def dollars(price: float) -> str:
    """Whole dollars, half up, so 14.5 reads $15."""
    return "$%s" % format(math.floor(price + 0.5), ",d")


def cents(price: float) -> str:
    return "$%s" % format(price, ",.2f")


def count(n: int, word: str) -> str:
    return "%s %s%s" % (format(n, ",d"), word, "" if n == 1 else "s")


def when(value: object) -> str:
    """'Dec 9, 2026' for a day, 'Dec 2026' for a month, otherwise empty."""
    v = text(value)
    m = DAY.match(v)
    if m:
        try:
            d = date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return ""
        return "%s %d, %d" % (MONTHS[d.month - 1], d.day, d.year)
    m = MONTH.match(v)
    if m and 1 <= int(m[2]) <= 12:
        return "%s %s" % (MONTHS[int(m[2]) - 1], m[1])
    return ""


def safe_url(value: object) -> str | None:
    """The URL when it is a plain https link with a host and no credentials, else None."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in value):
        return None
    try:
        parts = urlsplit(value)
        parts.port  # raises on a malformed port
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or "@" in parts.netloc:
        return None
    return value


def host(url: str) -> str:
    name = (urlsplit(url).hostname or "").lower()
    return name[4:] if name.startswith("www.") else name


def public_host(name: str) -> bool:
    """True when the name has public DNS host syntax. Nothing is looked up."""
    labels = name.split(".")
    if len(name) > 253 or len(labels) < 2 or not all(HOST_LABEL.fullmatch(p) for p in labels):
        return False
    if not HOST_TOP.fullmatch(labels[-1]):
        return False
    return not any(name == s or name.endswith("." + s) for s in LOCAL_ONLY)


def platform(name: str) -> bool:
    return any(name == p or name.endswith("." + p) for p in PLATFORMS)


def group_key(row: dict) -> str:
    brand = text(row.get("brand"))
    return "b:" + brand if brand else "i:" + str(row.get("id"))


def item_anchor(source: str, channel: str | None, dish: str) -> str:
    """The stable id of one checked menu row, shared with search results."""
    key = "%s\n%s\n%s" % (source, channel or "", dish.strip())
    return "dish-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def place_href(rid: str) -> str:
    return "/place/" + quote(rid, safe="")


def list_href(**params: str) -> str:
    pairs = [(k, v) for k, v in params.items() if v]
    return "/?" + urlencode(pairs) if pairs else "/"


# ---- data ----------------------------------------------------------------------


def sources(r: dict) -> list[dict]:
    out = []
    for s in r.get("sources") if isinstance(r.get("sources"), list) else []:
        url = safe_url(s.get("url")) if isinstance(s, dict) else None
        if url:
            out.append({"label": text(s.get("label")), "url": url})
    return out


def atmosphere(r: dict) -> dict | None:
    """A fresh {"note", "checked", "sources"} copy of the record's atmosphere note, or None.

    All or nothing. Any malformed part, or a note with no source, drops the whole note.
    Extra keys in the data are never copied.
    """
    a = r.get("atmosphere") if isinstance(r, dict) else None
    if not isinstance(a, dict):
        return None
    note = a.get("note")
    if not isinstance(note, str) or any(unicodedata.category(c) in NOTE_REFUSED for c in note):
        return None
    note = " ".join(note.split())
    if not NOTE_MIN <= len(note) <= NOTE_MAX or len(re.findall(r"\w+", note)) < 2:
        return None
    checked = a.get("checked")
    if not isinstance(checked, str) or not checked.isascii() or not DAY.fullmatch(checked) or not when(checked):
        return None
    urls = a.get("sources")
    if not isinstance(urls, list) or not 1 <= len(urls) <= NOTE_SOURCES:
        return None
    if not all(isinstance(u, str) and u.isascii() and len(u) <= 500 and safe_url(u)
               and public_host(urlsplit(u).hostname or "") for u in urls):
        return None
    # Two links count as one when only host case, a leading www., an empty path or a fragment sets them apart.
    seen = set()
    for u in urls:
        parts = urlsplit(u)
        seen.add((host(u), parts._replace(netloc="", path=parts.path or "/", fragment="").geturl()))
    if len(seen) != len(urls):
        return None
    return {"note": note, "checked": checked, "sources": list(urls)}


def menus(r: dict) -> list[dict]:
    """Checked menu groups. A group without a safe https source is dropped."""
    out = []
    for g in r.get("menus") if isinstance(r.get("menus"), list) else []:
        source = safe_url(g.get("source")) if isinstance(g, dict) else None
        if not source:
            continue
        items = []
        for it in g.get("items") if isinstance(g.get("items"), list) else []:
            dish = text(it.get("dish")) if isinstance(it, dict) else ""
            if not dish:
                continue
            raw = it.get("methods") if isinstance(it.get("methods"), list) else []
            methods = [m for m in METHODS if m in raw]
            items.append({"dish": dish, "price": amount(it.get("price")), "methods": methods})
        checked = text(g.get("checked"))
        channel = g.get("channel")
        out.append({
            "source": source,
            "checked": checked if DAY.match(checked) else "",
            "channel": channel if channel in CHANNEL else None,
            "items": items,
        })
    return out


def samples(r: dict, checked: list[dict]) -> list[dict]:
    """Older sample prices, skipping any dish a checked menu group already lists."""
    seen = {dish_key(it["dish"]) for g in checked for it in g["items"]}
    out = []
    for m in r.get("menu") if isinstance(r.get("menu"), list) else []:
        dish = text(m.get("dish")) if isinstance(m, dict) else ""
        if dish and dish_key(dish) not in seen:
            out.append({"dish": dish, "price": amount(m.get("price"))})
    return out


@functools.lru_cache(maxsize=2)
def host_owners(guide) -> dict[str, set]:
    """Each host in the guide's links with the restaurant groups that link to it."""
    owners: dict[str, set] = {}
    for row in guide.by_id.values():
        if not isinstance(row, dict):
            continue
        key = group_key(row)
        urls = [s["url"] for s in sources(row)] + [g["source"] for g in menus(row)]
        for url in urls:
            owners.setdefault(host(url), set()).add(key)
    return owners


def links(guide, r: dict, checked: list[dict], srcs: list[dict]) -> tuple:
    """(menu url, menu label, website url). The website is shown only for an own site.

    A host counts as the restaurant's own when a checked restaurant menu sits on it,
    no other restaurant in the guide links to it and it is not a listing platform.
    """
    owners = host_owners(guide)
    key = group_key(r)
    own = ""
    for g in checked:
        h = host(g["source"])
        if g["channel"] == "restaurant" and not platform(h) and owners.get(h) == {key}:
            own = h
            break
    menu_url, menu_label = None, ""
    if own:
        menu_url = next(g["source"] for g in checked if g["channel"] == "restaurant" and host(g["source"]) == own)
        menu_label = "Menu"
    else:
        first = checked[0]["source"] if checked else next(
            (s["url"] for s in srcs if s["label"].lower() == "menu prices"), None)
        if first:
            menu_url, menu_label = first, "Menu on " + host(first)
    website = next(
        (s["url"] for s in srcs if own and host(s["url"]) == own and s["label"].lower() == "restaurant details"),
        None,
    )
    return menu_url, menu_label, website


# ---- page parts ----------------------------------------------------------------


def head(title: str, description: str, canonical: str) -> str:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>%s</title>\n"
        '<meta name="description" content="%s">\n'
        '<link rel="canonical" href="%s">\n'
        '<meta name="theme-color" content="#FFFFFF" media="(prefers-color-scheme: light)">\n'
        '<meta name="theme-color" content="#0A0A0B" media="(prefers-color-scheme: dark)">\n'
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
        '<link rel="stylesheet" href="/base.css">\n'
        '<link rel="stylesheet" href="/place.css">\n'
        "</head>\n<body>\n"
        '<a class="skip" href="#main">Skip to content</a>\n'
    ) % (esc(title), esc(description), esc(canonical))


def header(city: str, name: str) -> str:
    crumbs = [
        '<a class="chip" href="/" aria-label="956, Valley Table, all places">956</a>',
        '<span class="sep" aria-hidden="true">/</span>',
    ]
    if city:
        crumbs += [
            '<a class="crumb" href="%s">%s</a>' % (esc(list_href(city=city)), esc(city)),
            '<span class="sep" aria-hidden="true">/</span>',
        ]
    crumbs.append('<span class="crumb-here" aria-current="page">%s</span>' % esc(name))
    return (
        '<header class="top"><div class="wrap top-in">\n'
        '<nav class="crumbs" aria-label="Breadcrumb">%s</nav>\n'
        '<a class="top-link" href="/#about">About</a>\n'
        "</div></header>\n"
    ) % "".join(crumbs)


def note(activity: str) -> str:
    if activity == "recent":
        return ""
    if activity == "indirect":
        return (
            '<div class="note-quiet"><span class="note-label">Not recently confirmed</span>'
            '<span class="note-text">Listed as operating, with no dated sign of service in the last 90 days.</span></div>\n'
        )
    return (
        '<div class="note-warn"><span class="note-label">Unconfirmed, call first</span>'
        '<span class="note-text">Nothing recent shows whether it is operating. Call before you go.</span></div>\n'
    )


def hero(r: dict, name: str, city: str, street: str, activity: str, buttons: list, items: int) -> str:
    cuisine, food = text(r.get("cuisine")), text(r.get("food"))
    address = ", ".join(p for p in (street, city + ", TX" if city else "") if p)
    out = ['<div class="wrap hero">\n']
    if cuisine:
        out.append('<p class="kicker">%s</p>\n' % esc(cuisine))
    out.append('<h1 class="name">%s</h1>\n' % esc(name))
    if food:
        out.append('<p class="dish">%s</p>\n' % esc(food))
    if address:
        out.append('<p class="addr">%s</p>\n' % esc(address))
    out.append(note(activity))
    out.append('<div class="actions">')
    for i, (url, label) in enumerate(buttons):
        out.append('<a class="btn%s" href="%s" rel="noopener noreferrer">%s</a>'
                   % (" btn-primary" if i == 0 else "", esc(url), esc(label)))
    out.append("</div>\n")
    if items:
        out.append('<a class="jump" href="#h-menus">See %s</a>\n' % esc(count(items, "checked menu item")))
    out.append("</div>\n")
    return "".join(out)


def bar_class(n: int, top: int) -> str:
    if n <= 0 or top <= 0:
        return "p0"
    pct = 2 * round(50 * n / top)
    return "p%d" % max(4, min(100, pct))


def bands(summary: dict) -> list[int] | None:
    raw = summary.get("bands")
    if not isinstance(raw, list) or len(raw) != 5:
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in raw):
        return None
    return raw


def price_section(r: dict, summary: dict, checked: list[dict]) -> str:
    price = amount(r.get("price"))
    counts = bands(summary)
    median = amount(summary.get("median"))
    out = ['<section class="sec s-price" aria-labelledby="h-price">\n'
           '<h2 class="label" id="h-price">Est. per person</h2>\n']
    if price is None:
        out.append('<p class="est-none">no price</p>\n')
        if median is not None:
            out.append('<p class="est-line">Guide median %s.</p>\n' % cents(median))
    else:
        mine = catalog.band(price)
        out.append('<div class="est">\n<p class="est-fig">%s</p>\n' % dollars(price))
        if counts:
            top = max(counts[:4])
            out.append('<div class="bars" aria-hidden="true">')
            for i in range(4):
                out.append('<span class="bar%s %s"></span>' % (" bar-on" if i == mine else "", bar_class(counts[i], top)))
            out.append('</div>\n<span></span>\n<div class="bar-names" aria-hidden="true">')
            for i, label in enumerate(BAND_NAMES):
                out.append('<span%s>%s</span>' % (' class="on"' if i == mine else "", esc(label)))
            out.append("</div>\n")
        out.append("</div>\n")
        line = []
        if counts and 0 <= mine < 4:
            line.append(BAND_SENTENCE[mine].format(n=format(counts[mine], ",d"), t=format(sum(counts[:4]), ",d")))
        if median is not None:
            line.append("Guide median %s." % cents(median))
        if line:
            out.append('<p class="est-line">%s</p>\n' % esc(" ".join(line)))
        basis = BASIS.get(text(r.get("priceBasis")), "")
        out.append('<p class="fine">%s</p>\n' % esc(("One meal before tax, tip and fees. " + basis).strip()))
    rows = samples(r, checked)
    if rows:
        out.append('<h3 class="rule-head"><span>Sample menu item</span><span>Price</span></h3>\n')
        out.append(item_rows(rows, "Sample menu items and prices"))
        out.append('<p class="fine-sm">%s</p>\n' % (
            "Single items before tax, from earlier checks with no source date. Prices change."
            if checked else "Single items before tax. Prices change."))
    out.append("</section>\n")
    return "".join(out)


def diners_section(a: dict | None) -> str:
    """The sourced atmosphere note for this address, or nothing without a valid one."""
    if not a:
        return ""
    hosts = [host(u) for u in a["sources"]]
    out = ['<section class="sec s-diners" aria-labelledby="h-diners">\n'
           '<h2 class="label" id="h-diners">From diners</h2>\n'
           '<p class="diners-note">%s</p>\n' % esc(a["note"]),
           '<p class="fine-sm">A summary of what diners report, checked %s. Your visit may differ.</p>\n'
           % esc(when(a["checked"])),
           '<ul class="diners-src">']
    for i, (url, name) in enumerate(zip(a["sources"], hosts), 1):
        label = "Reports on " + name + (", page %d" % i if hosts.count(name) > 1 else "")
        out.append('<li><a href="%s" rel="noopener noreferrer">%s</a></li>' % (esc(url), esc(label)))
    out.append("</ul>\n</section>\n")
    return "".join(out)


def item_row(it: dict, anchor: str = "", source: str = "", about: str = "") -> str:
    """One item. A checked row also gets its anchor, a line naming its source and a link there."""
    tags = "".join('<span class="tag">%s</span>' % esc(m.capitalize()) for m in it.get("methods") or ())
    price = it["price"]
    cell = esc(cents(price)) if price is not None else '<span class="none">not listed</span>'
    meta = link = ""
    if source:
        meta = '<span class="row-meta" aria-hidden="true">%s</span>' % esc(about)
        link = ('<td class="src"><a href="%s" rel="noopener noreferrer">Source'
                '<span class="vh"> for %s: %s</span></a></td>') % (esc(source), esc(it["dish"]), esc(about))
    return '<tr%s><th scope="row">%s%s%s</th><td>%s</td>%s</tr>' % (
        ' id="%s"' % anchor if anchor else "", esc(it["dish"]),
        ' <span class="tags">%s</span>' % tags if tags else "", meta, cell, link)


def checked_table(g: dict, used: set) -> str:
    """Every row of one checked source, none folded, each with its anchor and source link.

    A repeat of the same dish from the same source and channel keeps its row but not the id.
    """
    name = host(g["source"])
    about = " · ".join(p for p in (name, CHANNEL.get(g["channel"] or "", ""),
                                   "Checked " + when(g["checked"]) if g["checked"] else "") if p)
    rows = []
    for it in g["items"]:
        anchor = item_anchor(g["source"], g["channel"], it["dish"])
        rows.append(item_row(it, "" if anchor in used else anchor, g["source"], about))
        used.add(anchor)
    return '<table class="items checked"><caption class="vh">%s</caption><tbody>%s</tbody></table>\n' % (
        esc("Items listed by " + name), "".join(rows))


def item_rows(items: list[dict], caption: str) -> str:
    """A table of items. A long list shows its first rows and folds the rest into a details box."""
    def table(part: list[dict], cap: str) -> str:
        return '<table class="items"><caption class="vh">%s</caption><tbody>%s</tbody></table>\n' % (
            esc(cap), "".join(item_row(it) for it in part))

    if len(items) <= FOLD_AFTER:
        return table(items, caption)
    rest = items[SHOW_ROWS:]
    return table(items[:SHOW_ROWS], caption) + (
        '<details class="more-rows"><summary>Show %s more %s</summary>\n%s</details>\n'
        % (format(len(rest), ",d"), "item" if len(rest) == 1 else "items", table(rest, caption + ", continued")))


def menus_section(checked: list[dict], sibling: dict | None) -> str:
    total = sum(len(g["items"]) for g in checked)
    if not total and not sibling:
        return ""
    out = ['<section class="sec s-menus" aria-labelledby="h-menus">\n'
           '<h2 class="label" id="h-menus">Checked menu items</h2>\n']
    if not total:
        out.append(
            '<p class="lead">No menu has been checked at this address. <a href="%s">See %s from the %s location</a>.</p>\n'
            '<p class="fine-sm">Locations are assumed to share a menu, but items and prices can differ by address.</p>\n'
            % (esc(place_href(sibling["id"])), esc(count(sibling["items"], "checked menu item")), esc(sibling["address"])))
        out.append("</section>\n")
        return "".join(out)
    out.append('<p class="fine">%s from %s. Each list shows what that source had on the day it was checked and may be partial. '
               "Cooking methods appear only where the source states them.</p>\n"
               % (esc(count(total, "item")), esc(count(len(checked), "checked source"))))
    used: set = set()
    for g in checked:
        name = host(g["source"])
        meta = [CHANNEL.get(g["channel"] or "", ""), "Checked " + when(g["checked"]) if g["checked"] else ""]
        out.append('<div class="group">\n<h3 class="group-head"><a href="%s" rel="noopener noreferrer">%s</a>'
                   '<span class="group-meta">%s</span></h3>\n'
                   % (esc(g["source"]), esc(name), esc(" · ".join(m for m in meta if m))))
        if g["channel"] == "delivery":
            out.append('<p class="fine-sm">Delivery app prices often run higher than ordering at the counter.</p>\n')
        if g["items"]:
            out.append(checked_table(g, used))
        else:
            out.append('<p class="fine-sm">No items recorded from this source.</p>\n')
        out.append("</div>\n")
    out.append('<p class="fine-sm">Single items before tax, separate from the estimate above. Prices change.</p>\n'
               "</section>\n")
    return "".join(out)


def week_of(raw: str) -> list[str] | None:
    days = list(hours.week(raw))
    if len(days) != 7 or not all(isinstance(d, str) and d for d in days):
        return None
    return days


def day_runs(days: list[str]) -> list[tuple[int, int, str]]:
    runs: list[tuple[int, int, str]] = []
    for i, v in enumerate(days):
        if runs and runs[-1][2] == v:
            runs[-1] = (runs[-1][0], i, v)
        else:
            runs.append((i, i, v))
    return runs


def run_name(a: int, b: int) -> str:
    if a == b:
        return DAYS[a]
    if b == a + 1:
        return "%s and %s" % (DAYS[a], DAYS[b])
    return "%s to %s" % (DAYS[a], DAYS[b])


def shown_time(value: str) -> str:
    return "closed" if value == "Closed" else value


def hours_section(r: dict, today: int) -> str:
    raw = text(r.get("hours"))
    days = week_of(raw) if raw else None
    out = ['<section class="sec s-hours" aria-labelledby="h-hours">\n'
           '<h2 class="label" id="h-hours">Listed hours</h2>\n']
    if not raw or (days and all(d == "not listed" for d in days)):
        out.append('<p class="hours-big hours-none">not listed</p>\n')
    elif days is None or "unclear" in days:
        out.append('<p class="hours-big">Unclear</p>\n<p class="hours-raw">%s</p>\n'
                   '<p class="fine-sm">Shown as listed. Call to confirm.</p>\n' % esc(raw))
    else:
        out.append('<p class="hours-big">Today, %s</p>\n' % esc(shown_time(days[today])))
        out.append('<table class="week"><caption class="vh">Hours by day as listed</caption><tbody>')
        for a, b, v in day_runs(days):
            out.append('<tr%s><th scope="row">%s</th><td>%s</td></tr>' % (
                ' class="is-today"' if a <= today <= b else "", esc(run_name(a, b)), esc(shown_time(v))))
        out.append('</tbody></table>\n<p class="fine-sm">Hours can change. Call to confirm.</p>\n')
    out.append("</section>\n")
    return "".join(out)


def know_section(r: dict, activity: str, srcs: list[dict]) -> str:
    out = ['<section class="sec s-know" aria-labelledby="h-know">\n'
           '<h2 class="label" id="h-know">How we know</h2>\n']
    service = when(r.get("serviceDate"))
    if activity == "recent" and service:
        out.append('<p class="know-service">Last sign of service %s</p>\n' % esc(service))
    checked = when(r.get("checked"))
    if checked:
        out.append('<p class="know-checked">Last checked %s</p>\n' % esc(checked))
    description = text(r.get("description"))
    if description:
        out.append('<p class="know-note">%s</p>\n' % esc(description))
    if srcs:
        out.append('<h3 class="rule-head"><span>Source</span><span>Site</span></h3>\n<ol class="sources">')
        for i, s in enumerate(srcs, 1):
            name = host(s["url"])
            out.append('<li><span class="src-n" aria-hidden="true">%02d</span>'
                       '<a href="%s" rel="noopener noreferrer">%s</a><span class="src-host">%s</span></li>'
                       % (i, esc(s["url"]), esc(s["label"] or name), esc(name)))
        out.append("</ol>\n")
    out.append("</section>\n")
    return "".join(out)


def address_of(row: dict) -> str:
    return ", ".join(p for p in (text(row.get("street")), text(row.get("city"))) if p) or text(row.get("name"))


def locations_section(r: dict, brand: str, siblings: list[dict]) -> str:
    if not brand or not siblings:
        return ""
    out = ['<section class="sec s-locs" aria-labelledby="h-locs">\n'
           '<h2 class="label" id="h-locs">%s of %s</h2>\n' % (esc(count(len(siblings) + 1, "location")), esc(brand)),
           '<p class="fine-sm">Prices, hours and evidence on this page belong to this address.</p>\n<ul class="locs">']
    for row in [r] + siblings:
        price = amount(row.get("price"))
        items = sum(len(g["items"]) for g in menus(row))
        facts = ["This location" if row is r else "", dollars(price) + " est." if price is not None else "no price",
                 count(items, "checked menu item") if items else ""]
        place = ('<span class="loc-name" aria-current="page">%s</span>' % esc(address_of(row)) if row is r
                 else '<a class="loc-name" href="%s">%s</a>' % (esc(place_href(row["id"])), esc(address_of(row))))
        out.append('<li>%s<span class="loc-meta">%s</span></li>' % (place, esc(" · ".join(f for f in facts if f))))
    out.append("</ul>\n</section>\n")
    return "".join(out)


def kind(facet: str) -> str:
    """'Mexican places', 'Cafes and bakeries', 'other places'."""
    if facet == "Other":
        return "other places"
    return facet if facet.endswith("s") else facet + " places"


def related(rows: list[dict], key: str, city: str, facet: str) -> tuple[list[dict], set]:
    """Up to three places from other restaurants, same city and facet first, widening only when short."""
    def facets(x):
        return x.get("facets") if isinstance(x.get("facets"), list) else []

    tiers = (
        ("facet-city", lambda x: x.get("city") == city and facet in facets(x)),
        ("city", lambda x: x.get("city") == city),
        ("facet", lambda x: facet in facets(x)),
        ("any", lambda x: True),
    )
    picked, used, keys = [], set(), {key}
    for name, test in tiers:
        for x in rows:
            if len(picked) == RELATED:
                return picked, used
            k = group_key(x)
            if k not in keys and test(x):
                keys.add(k)
                picked.append(x)
                used.add(name)
    return picked, used


def card(x: dict) -> str:
    activity = x.get("activity")
    flag = ""
    if activity == "indirect":
        flag = '<span class="card-quiet">Not recently confirmed</span>'
    elif activity != "recent":
        flag = '<span class="card-warn">Unconfirmed, call first</span>'
    price = amount(x.get("price"))
    price_html = ('<span class="card-price">%s</span>' % dollars(price) if price is not None
                  else '<span class="card-noprice">no price</span>')
    listed = text(x.get("listed"))
    if listed == "unclear":
        hours_text = "Unclear, see page"
    elif listed == "Closed":
        hours_text = "Listed closed today"
    elif listed and listed != "not listed":
        hours_text = "Listed today " + listed
    else:
        hours_text = ""

    def fact(label: str, value: str) -> str:
        if value:
            return "<dt>%s</dt><dd>%s</dd>" % (label, esc(value))
        return '<dt>%s</dt><dd class="none">not listed</dd>' % label

    return (
        '<li class="card"><a href="%s">'
        '<div class="card-top"><span class="card-city">%s</span>%s</div>'
        '<div class="card-main"><span class="card-name">%s</span>%s</div>'
        '<div class="card-cuisine">%s</div>'
        '<dl class="card-facts">%s%s%s</dl>'
        "</a></li>"
    ) % (
        esc(place_href(str(x.get("id")))), esc(text(x.get("city"))), flag, esc(text(x.get("name"))), price_html,
        esc(text(x.get("cuisine"))), fact("Dish", text(x.get("food"))), fact("Hours", hours_text),
        fact("Street", text(x.get("street"))),
    )


def more_section(rows: list[dict], key: str, city: str, facet: str) -> str:
    picked, used = related(rows, key, city, facet)
    k = kind(facet)
    if used <= {"facet-city"}:
        title = "More %s in %s" % (k, city) if city else "More %s" % k
    elif used <= {"facet-city", "city"} and city:
        title = "More places in %s" % city
    elif used <= {"facet-city", "facet"}:
        title = "More %s" % k
    else:
        title = "More places"
    out = ['<section class="sec s-more" aria-labelledby="h-more">\n'
           '<h2 class="more-title" id="h-more">%s</h2>\n' % esc(title)]
    if picked:
        out.append('<ul class="cards">%s</ul>\n' % "".join(card(x) for x in picked))
    label = "All %s in %s" % (k, city) if city else "All %s" % k
    out.append('<a class="more-link" href="%s">%s</a>\n</section>\n' % (esc(list_href(city=city, cuisine=facet)), esc(label)))
    return "".join(out)


FOOTER = (
    '<footer class="foot"><div class="foot-rule"><div class="wrap foot-in">\n'
    '<div class="foot-brand">'
    '<p class="foot-mark"><span class="chip">956</span><span class="sep" aria-hidden="true">/</span>'
    '<span class="foot-name">Valley Table</span></p>'
    '<p class="foot-baton">Powered by Baton</p>'
    '<p class="foot-region">Rio Grande Valley, Texas</p></div>\n'
    '<p class="foot-note">Not affiliated with any restaurant listed. Hours and prices change, so check with the restaurant before you go.</p>\n'
    '<p class="foot-links"><a href="/#about">How this guide is made</a><a href="/#agents">For agents</a></p>\n'
    "</div></div></footer>\n</body>\n</html>\n"
)


# ---- the page ------------------------------------------------------------------


def render(guide, rid: str, summary: dict) -> str:
    """The complete place page for one restaurant id. Raises KeyError for an unknown id."""
    r = guide.by_id[rid]
    today = date.fromisoformat(summary["today"]).weekday()
    rows = [x for x in summary.get("restaurants") or [] if isinstance(x, dict)]
    me = next((x for x in rows if x.get("id") == rid), {})
    order = {x.get("id"): i for i, x in enumerate(rows)}

    name = text(r.get("name")) or "Unnamed place"
    city, street, brand = text(r.get("city")), text(r.get("street")), text(r.get("brand"))
    activity = r.get("activity") if r.get("activity") in ("recent", "indirect") else "unknown"
    facets = me.get("facets") if isinstance(me.get("facets"), list) and me.get("facets") else ["Other"]
    facet = str(facets[0])
    key = group_key(r)

    checked = menus(r)
    srcs = sources(r)
    siblings = []
    if brand:
        siblings = [x for x in guide.by_id.values()
                    if isinstance(x, dict) and x.get("id") != rid and text(x.get("brand")) == brand]
        siblings.sort(key=lambda x: (order.get(x.get("id"), len(order)), fold(address_of(x))))

    sibling = None
    if not any(g["items"] for g in checked):
        best = max(siblings, key=lambda x: sum(len(g["items"]) for g in menus(x)), default=None)
        best_count = sum(len(g["items"]) for g in menus(best)) if best else 0
        if best_count:
            sibling = {"id": best["id"], "items": best_count, "address": address_of(best)}

    menu_url, menu_label, website = links(guide, r, checked, srcs)
    maps = MAPS + quote(", ".join(p for p in (name, street, city, "TX") if p), safe="")
    buttons = [(maps, "Open in Maps")]
    if menu_url:
        buttons.append((menu_url, menu_label))
    if website:
        buttons.append((website, "Website"))

    # A name shared with another record, such as a brand's other locations, adds the street.
    same = sum(1 for x in guide.by_id.values() if isinstance(x, dict) and fold(text(x.get("name"))) == fold(name))
    where = ", ".join(p for p in ((street if same > 1 else ""), city) if p)
    title = "%s, %s · Valley Table" % (name, where) if where else "%s · Valley Table" % name
    price = amount(r.get("price"))
    cuisine = text(r.get("cuisine")).rstrip(".")
    description = " ".join(p for p in (
        "%s at %s, TX." % (name, ", ".join(q for q in (street, city) if q)) if street or city else name + ".",
        cuisine + "." if cuisine else "",
        "Est. %s per person." % dollars(price) if price is not None else "",
        "Listed hours, menu prices and sources.",
    ) if p)

    return "".join((
        head(title, description, guide.page_url(rid)),
        header(city, name),
        '<main id="main" class="place">\n',
        hero(r, name, city, street, activity, buttons, sum(len(g["items"]) for g in checked)),
        '<div class="wrap body"><div class="cols">\n<div class="col-main">\n',
        diners_section(atmosphere(r)),
        price_section(r, summary, checked),
        menus_section(checked, sibling),
        know_section(r, activity, srcs),
        '</div>\n<div class="col-side">\n',
        hours_section(r, today),
        locations_section(r, brand, siblings),
        more_section(rows, key, city, facet),
        "</div>\n</div></div>\n</main>\n",
        FOOTER,
    ))
