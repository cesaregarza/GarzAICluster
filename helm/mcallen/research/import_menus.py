#!/usr/bin/env python3
"""Offline importer for operator-reviewed Valley Table menu posts.

Reads explicitly selected posts from a private SQLite snapshot in read-only
mode, validates them, and merges the selected dishes into a copy of the public
snapshot. Standard library only, no network. The site never imports this file.

    python3 helm/mcallen/research/import_menus.py --db PRIVATE.db \
        --conversation THREAD --selection APPROVED.json \
        --base snapshot.json --out new.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import decimal
import hashlib
import ipaddress
import json
import math
import os
import pathlib
import re
import sqlite3
import sys
import unicodedata
from urllib.parse import urlsplit

MAX_OUTPUT_BYTES = 620_000
MAX_SELECTION_BYTES = 1_000_000
MAX_BASE_BYTES = 2_000_000
MAX_POST_BYTES = 65_536
MAX_SELECTIONS = 500
MAX_POST_ITEMS = 200
MAX_DISH_CHARS = 110
MAX_URL_CHARS = 300

CHANNELS = frozenset({"restaurant", "pickup", "delivery", "listing"})
METHODS = frozenset(
    {"fried", "grilled", "smoked", "baked", "roasted", "steamed", "boiled", "raw"}
)
MIN_PRICE = decimal.Decimal("0.01")
MAX_PRICE = decimal.Decimal("500")

MESSAGE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
RESTAURANT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
AT_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:\+00:00|Z)"
)

# Dish text rules. Letters, marks, digits, single spaces, ordinary
# punctuation and a few price or label symbols are allowed.
DISH_BANNED_CHARS = frozenset("@_\\{}[]<>`|~^=")
DISH_EXTRA_SYMBOLS = frozenset("+$°®™©×")
DISH_LINK_RE = re.compile(
    r"(?:[a-z][a-z0-9+.-]*\s*:\s*/)|(?:\b(?:https?|ftp|file|javascript|data|mailto|tel)\s*:)"
    r"|www\.|[^\W_](?:[\w-]*[^\W_])?\.[^\W\d_]{2,63}(?![\w-])",
    re.IGNORECASE,
)
# Dots that NFKC leaves alone but readers still take as a domain separator.
DISH_DOTS = {0x3002: ".", 0xFF0E: ".", 0xFF61: "."}
DISH_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]*);", re.IGNORECASE)
DISH_INSTRUCTION_RE = re.compile(
    r"\b(?:ignore|disregard|instructions?|prompt|system|assistant|override|execute"
    r"|click|visit|subscribe|password|token|follow\s+us|dm\s+us|text\s+us|call\s+us"
    r"|email\s+us)\b",
    re.IGNORECASE,
)

# URL rules.
URL_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~/:?#=&,+"
)
PATH_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~/,+"
)
HOST_RE = re.compile(
    r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}"
)
BLOCKED_HOST_SUFFIXES = (
    "localhost", "local", "localdomain", "internal", "intranet", "lan", "home",
    "corp", "private", "test", "example", "invalid", "onion", "arpa", "ts.net",
    "tailscale.net", "nip.io", "sslip.io", "xip.io", "example.com",
    "example.net", "example.org",
)
SENSITIVE_PATH_RE = re.compile(
    r"(?:^|[/._,+-])(?:token|session|sessionid|sid|auth|oauth|login|signin|logout"
    r"|account|cart|checkout|receipt|invoice|customer|user|profile|unsubscribe"
    r"|reset|track|tracking|redirect|admin)(?:[/._,+-]|\Z)",
    re.IGNORECASE,
)
PDF_FRAGMENT_RE = re.compile(r"page=[1-9][0-9]{0,3}")
LOGANS_HOSTS = frozenset({"logansroadhouse.com", "www.logansroadhouse.com"})
LOGANS_PATH_RE = re.compile(r"/locations(?:/[a-z0-9-]{1,80}){1,4}/menu/?")
LOGANS_QUERY_RE = re.compile(r"category=[a-z0-9-]{1,40}&id=[1-9][0-9]{0,8}")


class MenuImportError(Exception):
    """A refusal. Messages name a place and a reason, never private content."""


class _DuplicateKey(Exception):
    pass


def fail(message: str):
    raise MenuImportError(message)


# ---------------------------------------------------------------- JSON


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey()
        out[key] = value
    return out


def _bad_constant(_name):
    raise ValueError("non-finite number")


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _exact_decimal(text):
    if len(text) > 64:
        raise ValueError("number is too long")
    value = decimal.Decimal(text)
    if not value.is_finite() or not -64 <= value.as_tuple().exponent <= 64:
        raise ValueError("number is out of range")
    return value


def strict_json(raw: str, where: str, *, exact: bool = False):
    if raw.startswith("﻿"):
        fail(f"{where}: byte order mark is not allowed")
    try:
        return json.loads(
            raw,
            object_pairs_hook=_pairs,
            parse_constant=_bad_constant,
            parse_float=_exact_decimal if exact else _finite_float,
        )
    except _DuplicateKey:
        fail(f"{where}: duplicate JSON key")
    except (ValueError, RecursionError, decimal.InvalidOperation):
        fail(f"{where}: invalid JSON")


def read_text(path, cap: int, where: str) -> str:
    try:
        with open(path, "rb") as handle:
            data = handle.read(cap + 1)
    except OSError:
        fail(f"{where}: cannot read file")
    if len(data) > cap:
        fail(f"{where}: input is too large")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        fail(f"{where}: not valid UTF-8")


def dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


# ---------------------------------------------------------------- values


def valid_day(value) -> bool:
    if not isinstance(value, str) or not DAY_RE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def clean_dish(value, where: str) -> str:
    if not isinstance(value, str):
        fail(f"{where}: dish must be text")
    if value != value.strip(" ") or not value:
        fail(f"{where}: dish is empty or padded")
    dish = unicodedata.normalize("NFC", value)
    if len(dish) > MAX_DISH_CHARS:
        fail(f"{where}: dish is too long")
    if "  " in dish:
        fail(f"{where}: dish has repeated spaces")
    has_letter = False
    for char in dish:
        category = unicodedata.category(char)
        if char == " ":
            continue
        if char in DISH_BANNED_CHARS:
            fail(f"{where}: dish has a disallowed character")
        if category[0] == "L":
            has_letter = True
        elif category[0] in "MNP":
            pass
        elif char in DISH_EXTRA_SYMBOLS:
            pass
        else:
            fail(f"{where}: dish has a disallowed character")
    if not has_letter:
        fail(f"{where}: dish has no letters")
    # Fullwidth and compatibility forms are checked as readers would see them.
    folded = unicodedata.normalize("NFKC", dish).translate(DISH_DOTS)
    if any(char in DISH_BANNED_CHARS for char in folded):
        fail(f"{where}: dish has a disallowed character")
    if DISH_LINK_RE.search(folded):
        fail(f"{where}: dish contains a link")
    if DISH_ENTITY_RE.search(folded):
        fail(f"{where}: dish contains markup")
    if DISH_INSTRUCTION_RE.search(folded):
        fail(f"{where}: dish contains instructions")
    return dish


def clean_price(value, where: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, decimal.Decimal)):
        fail(f"{where}: price must be a number or null")
    if isinstance(value, float) and not math.isfinite(value):
        fail(f"{where}: price must be finite")
    try:
        amount = decimal.Decimal(str(value))
    except (decimal.InvalidOperation, ValueError):
        fail(f"{where}: price is not a number")
    if not amount.is_finite() or not MIN_PRICE <= amount <= MAX_PRICE:
        fail(f"{where}: price is out of range")
    if amount.as_tuple().exponent < -2 and amount != amount.quantize(MIN_PRICE):
        fail(f"{where}: price has more than two decimals")
    amount = amount.quantize(MIN_PRICE)
    if amount == amount.to_integral_value():
        return int(amount)
    return float(amount)


def clean_methods(value, where: str, *, public: bool) -> list[str]:
    """Public `methods` is always a list. Post `method` is a name, a list or null."""
    if public:
        if not isinstance(value, list):
            fail(f"{where}: methods must be a list")
    elif value is None:
        return []
    elif isinstance(value, str):
        value = [value]
    elif not isinstance(value, list) or not value:
        fail(f"{where}: method is not allowed")
    if any(not isinstance(method, str) or method not in METHODS for method in value):
        fail(f"{where}: method is not allowed")
    if len(set(value)) != len(value):
        fail(f"{where}: methods are repeated")
    return list(value)


def clean_item(obj, where: str, *, exact: bool) -> dict:
    if not isinstance(obj, dict):
        fail(f"{where}: item must be an object")
    keys = set(obj)
    if exact:
        if keys != {"dish", "price", "methods"}:
            fail(f"{where}: item keys are not exactly dish, price and methods")
        methods = clean_methods(obj["methods"], where, public=True)
    else:
        if "dish" not in keys or not keys <= {"dish", "price", "method"}:
            fail(f"{where}: item keys are not dish, price and method")
        methods = clean_methods(obj.get("method"), where, public=False)
    return {
        "dish": clean_dish(obj["dish"], where),
        "price": clean_price(obj.get("price"), where),
        "methods": methods,
    }


def clean_url(value, where: str) -> str:
    bad = f"{where}: source link is not allowed"
    if not isinstance(value, str) or not 12 <= len(value) <= MAX_URL_CHARS:
        fail(bad)
    if any(char not in URL_CHARS for char in value):
        fail(bad)
    if not value.startswith("https://"):
        fail(bad)
    if value.count("?") > 1 or value.count("#") > 1:
        fail(bad)
    try:
        parts = urlsplit(value)
    except ValueError:
        fail(bad)
    host = parts.netloc
    if parts.scheme != "https" or not host or parts.hostname != host:
        fail(bad)
    if not HOST_RE.fullmatch(host):
        fail(bad)
    labels = host.split(".")
    if any(label.startswith("xn--") or label.startswith("-") for label in labels):
        fail(bad)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        fail(bad)
    for suffix in BLOCKED_HOST_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            fail(bad)
    path = parts.path
    if path and not path.startswith("/"):
        fail(bad)
    if any(char not in PATH_CHARS for char in path) or "//" in path:
        fail(bad)
    if any(segment in (".", "..") for segment in path.split("/")):
        fail(bad)
    if SENSITIVE_PATH_RE.search(path):
        fail(bad)
    if "?" in value:
        if not (
            host in LOGANS_HOSTS
            and LOGANS_PATH_RE.fullmatch(path)
            and LOGANS_QUERY_RE.fullmatch(parts.query)
            and "#" not in value
        ):
            fail(bad)
    if "#" in value:
        if not (
            path.lower().endswith(".pdf") and PDF_FRAGMENT_RE.fullmatch(parts.fragment)
        ):
            fail(bad)
    return value


def post_day(at, now: dt.datetime, where: str) -> tuple[dt.datetime, str]:
    if not isinstance(at, str) or not AT_RE.fullmatch(at):
        fail(f"{where}: post time is not UTC ISO time")
    try:
        moment = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        fail(f"{where}: post time is not UTC ISO time")
    moment = moment.astimezone(dt.timezone.utc)
    if moment.date() > now.astimezone(dt.timezone.utc).date():
        fail(f"{where}: post time is in the future")
    if moment.year < 2000:
        fail(f"{where}: post time is too old")
    return moment, moment.date().isoformat()


# ---------------------------------------------------------------- inputs


def parse_selection(raw: str) -> list[dict]:
    data = strict_json(raw, "selection file")
    if not isinstance(data, list) or not data:
        fail("selection file: expected a nonempty JSON array")
    if len(data) > MAX_SELECTIONS:
        fail("selection file: too many entries")
    seen = set()
    entries = []
    for number, entry in enumerate(data, 1):
        where = f"selection {number}"
        if not isinstance(entry, dict) or set(entry) != {"id", "sha256", "items"}:
            fail(f"{where}: entry keys are not exactly id, sha256 and items")
        message_id = entry["id"]
        if not isinstance(message_id, str) or not MESSAGE_ID_RE.fullmatch(message_id):
            fail(f"{where}: message id is malformed")
        if message_id in seen:
            fail(f"{where}: message id is repeated")
        seen.add(message_id)
        digest = entry["sha256"]
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            fail(f"{where}: sha256 is not lowercase hex")
        items = entry["items"]
        if not isinstance(items, list) or not items or len(items) > MAX_POST_ITEMS:
            fail(f"{where}: items must be a nonempty list")
        for index in items:
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                fail(f"{where}: item indices must be nonnegative integers")
        if len(set(items)) != len(items):
            fail(f"{where}: item indices are repeated")
        entries.append(
            {"number": number, "id": message_id, "sha256": digest, "items": list(items)}
        )
    return entries


def parse_base(raw: str) -> dict:
    base = strict_json(raw, "base snapshot")
    if not isinstance(base, dict):
        fail("base snapshot: expected a JSON object")
    if not valid_day(base.get("updated")):
        fail("base snapshot: updated is not a YYYY-MM-DD day")
    if not isinstance(base.get("research"), dict):
        fail("base snapshot: research must be an object")
    restaurants = base.get("restaurants")
    if not isinstance(restaurants, list):
        fail("base snapshot: restaurants must be a list")
    seen = set()
    for number, record in enumerate(restaurants, 1):
        where = f"base restaurant {number}"
        if not isinstance(record, dict):
            fail(f"{where}: expected an object")
        rid = record.get("id")
        if not isinstance(rid, str) or not rid:
            fail(f"{where}: id is missing")
        if rid in seen:
            fail(f"{where}: id is repeated")
        seen.add(rid)
        if "menus" in record:
            record["menus"] = clean_menus(record["menus"], where)
    return base


def clean_menus(menus, where: str) -> list[dict]:
    if not isinstance(menus, list):
        fail(f"{where}: menus must be a list")
    out = []
    groups = set()
    for number, entry in enumerate(menus, 1):
        place = f"{where} menu {number}"
        if not isinstance(entry, dict) or set(entry) != {
            "source", "channel", "checked", "items"
        }:
            fail(f"{place}: keys are not exactly source, channel, checked and items")
        source = clean_url(entry["source"], place)
        channel = entry["channel"]
        if not isinstance(channel, str) or channel not in CHANNELS:
            fail(f"{place}: channel is not allowed")
        if not valid_day(entry["checked"]):
            fail(f"{place}: checked is not a YYYY-MM-DD day")
        if (source, channel) in groups:
            fail(f"{place}: source and channel are repeated")
        groups.add((source, channel))
        items = entry["items"]
        if not isinstance(items, list) or not items or len(items) > MAX_POST_ITEMS:
            fail(f"{place}: items must be a nonempty list")
        out.append(
            {
                "source": source,
                "channel": channel,
                "checked": entry["checked"],
                "items": [clean_item(item, place, exact=True) for item in items],
            }
        )
    return out


def parse_post(text, where: str) -> dict:
    payload = strict_json(text, where, exact=True)
    if not isinstance(payload, dict) or set(payload) != {
        "kind", "id", "source", "channel", "items"
    }:
        fail(f"{where}: post keys are not exactly kind, id, source, channel and items")
    if payload["kind"] != "menu.v1":
        fail(f"{where}: post kind is not menu.v1")
    rid = payload["id"]
    if not isinstance(rid, str) or not RESTAURANT_ID_RE.fullmatch(rid):
        fail(f"{where}: restaurant id is malformed")
    source = clean_url(payload["source"], where)
    channel = payload["channel"]
    if not isinstance(channel, str) or channel not in CHANNELS:
        fail(f"{where}: channel is not allowed")
    items = payload["items"]
    if not isinstance(items, list) or not items or len(items) > MAX_POST_ITEMS:
        fail(f"{where}: items must be a nonempty list")
    # Every item is validated, selected or not, so a post with unsafe content
    # anywhere is refused as a whole.
    cleaned = [
        clean_item(item, f"{where} item {index}", exact=False)
        for index, item in enumerate(items)
    ]
    return {"rid": rid, "source": source, "channel": channel, "items": cleaned}


def fetch_posts(db_path, conversation: str, ids: list[str]) -> dict:
    path = pathlib.Path(db_path).resolve()
    if not path.is_file():
        fail("database: file not found")
    uri = path.as_uri() + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, isolation_level=None)
    except sqlite3.Error:
        fail("database: cannot open read only")
    rows = {}
    try:
        try:
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
            for message_id in ids:
                rows[message_id] = con.execute(
                    "SELECT id, conversation_id, text, at FROM posts"
                    " WHERE id = ? AND conversation_id = ?",
                    (message_id, conversation),
                ).fetchall()
            con.execute("ROLLBACK")
        except sqlite3.Error:
            fail("database: read failed")
    finally:
        con.close()
    return rows


# ---------------------------------------------------------------- merge


def dish_key(dish: str) -> str:
    return " ".join(dish.split()).casefold()


def price_key(price):
    return None if price is None else decimal.Decimal(str(price)).quantize(MIN_PRICE)


def merge_items(posts: list[dict]) -> list[dict]:
    merged = []
    seen = {}
    for post in posts:
        for item in post["selected"]:
            key = dish_key(item["dish"])
            sig = (price_key(item["price"]), frozenset(item["methods"]))
            if key in seen:
                if seen[key] != sig:
                    fail(
                        f"selection {post['number']}: selected dish conflicts"
                        " with another selected post for the same source"
                    )
                continue
            seen[key] = sig
            merged.append(dict(item, methods=list(item["methods"])))
    if len(merged) > MAX_POST_ITEMS:
        fail(f"selection {posts[0]['number']}: too many dishes for one source")
    return merged


def build(selections, rows, base: dict, now: dt.datetime) -> tuple[dict, dict]:
    by_rid = {record["id"]: record for record in base["restaurants"]}
    groups: dict[tuple, list[dict]] = {}
    for entry in selections:
        where = f"selection {entry['number']}"
        found = rows.get(entry["id"])
        # An absent post and one in another thread get the same refusal.
        if not found:
            fail(f"{where}: post not found")
        if len(found) != 1:
            fail(f"{where}: post is ambiguous")
        row_id, row_conversation, text, at = found[0]
        if row_id != entry["id"] or not isinstance(row_conversation, str):
            fail(f"{where}: post row is malformed")
        if not isinstance(text, str):
            fail(f"{where}: post text is not text")
        try:
            raw = text.encode("utf-8")
        except UnicodeEncodeError:
            fail(f"{where}: post text is not valid UTF-8")
        if len(raw) > MAX_POST_BYTES:
            fail(f"{where}: post text is too large")
        if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            fail(f"{where}: sha256 does not match the post")
        moment, day = post_day(at, now, where)
        post = parse_post(text, where)
        if post["rid"] not in by_rid:
            fail(f"{where}: restaurant is not in the base snapshot")
        if max(entry["items"]) >= len(post["items"]):
            fail(f"{where}: item index is out of range")
        selected = [post["items"][index] for index in entry["items"]]
        key = (post["rid"], post["source"], post["channel"])
        groups.setdefault(key, []).append(
            {
                "number": entry["number"],
                "moment": moment,
                "day": day,
                "selected": selected,
            }
        )

    superseded = 0
    latest_day = base["updated"]
    updates: dict[str, list[dict]] = {}
    for (rid, source, channel), posts in sorted(groups.items()):
        day = max(post["day"] for post in posts)
        current = sorted(
            (post for post in posts if post["day"] == day),
            key=lambda post: (post["moment"], post["number"]),
        )
        superseded += len(posts) - len(current)
        updates.setdefault(rid, []).append(
            {
                "number": current[0]["number"],
                "entry": {
                    "source": source,
                    "channel": channel,
                    "checked": day,
                    "items": merge_items(current),
                },
            }
        )
        latest_day = max(latest_day, day)

    replaced = 0
    for rid, new_entries in updates.items():
        record = by_rid[rid]
        menus = list(record.get("menus", []))
        for update in new_entries:
            entry = update["entry"]
            kept = []
            for old in menus:
                if (old["source"], old["channel"]) == (entry["source"], entry["channel"]):
                    if old["checked"] > entry["checked"]:
                        fail(
                            f"selection {update['number']}: base already has a newer"
                            " menu for this source"
                        )
                    replaced += 1
                    continue
                kept.append(old)
            kept.append(entry)
            menus = kept
        menus.sort(key=lambda menu: (menu["source"], menu["channel"]))
        record["menus"] = menus

    base["updated"] = latest_day
    summary = {
        "posts": len(selections),
        "groups": sum(len(v) for v in updates.values()),
        "restaurants": len(updates),
        "replaced": replaced,
        "superseded": superseded,
        "updated": latest_day,
    }
    return base, summary


def render(base: dict) -> bytes:
    pieces = []
    for key, value in base.items():
        if key == "restaurants" and value:
            lines = ",\n".join(dumps(record) for record in value)
            pieces.append(f"{dumps(key)}:[{lines}]")
        else:
            pieces.append(f"{dumps(key)}:{dumps(value)}")
    return ("{" + ",".join(pieces) + "}\n").encode("utf-8")


# ---------------------------------------------------------------- run


def _same_file(a: str, b: str) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def run(db, conversation, selection, base, out, *, now=None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    if (
        not isinstance(conversation, str)
        or not 1 <= len(conversation) <= 200
        or any(unicodedata.category(char)[0] in "CZ" and char != " " for char in conversation)
    ):
        fail("conversation: malformed thread id")
    for other in (db, selection, base):
        if _same_file(out, other):
            fail("output: must differ from every input")
    if os.path.lexists(out):
        fail("output: file already exists")
    if not os.path.isdir(os.path.dirname(os.path.abspath(out))):
        fail("output: folder does not exist")

    selections = parse_selection(read_text(selection, MAX_SELECTION_BYTES, "selection file"))
    snapshot = parse_base(read_text(base, MAX_BASE_BYTES, "base snapshot"))
    rows = fetch_posts(db, conversation, [entry["id"] for entry in selections])
    snapshot, summary = build(selections, rows, snapshot, now)
    data = render(snapshot)
    if len(data) > MAX_OUTPUT_BYTES:
        fail("output: snapshot exceeds the size cap")
    try:
        with open(out, "xb") as handle:
            handle.write(data)
    except FileExistsError:
        fail("output: file already exists")
    except OSError:
        fail("output: cannot write file")
    summary["bytes"] = len(data)
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Merge operator-reviewed menu posts into a Valley Table snapshot."
    )
    parser.add_argument("--db", required=True, help="private SQLite snapshot, opened read only")
    parser.add_argument("--conversation", required=True, help="thread id the posts must belong to")
    parser.add_argument("--selection", required=True, help="reviewed selection JSON")
    parser.add_argument("--base", required=True, help="current public snapshot JSON")
    parser.add_argument("--out", required=True, help="new snapshot path, must not exist")
    args = parser.parse_args(argv)
    try:
        summary = run(args.db, args.conversation, args.selection, args.base, args.out)
    except MenuImportError as error:
        print(f"import_menus: refused, {error}", file=sys.stderr)
        return 1
    print(
        "import_menus: wrote {bytes} bytes, {posts} posts, {groups} menu groups"
        " across {restaurants} restaurants, {replaced} replaced, {superseded}"
        " superseded, updated {updated}".format(**summary)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
