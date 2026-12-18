"""Tests for helm/mcallen/research/import_menus.py. Run with
python3 -B -m unittest discover -s helm/mcallen/tests
They build tiny synthetic databases and snapshots in temporary folders.
"""

import contextlib
import datetime as dt
import decimal
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import sqlite3
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "research" / "import_menus.py"


def load_module():
    spec = importlib.util.spec_from_file_location("valley_import_menus", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


im = load_module()

THREAD = "thread-synthetic-1"
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=dt.timezone.utc)
SOURCE = "https://tacosdelvalle.com/menu"
SECRET = "UnselectedSecretDish"

BASE = {
    "updated": "2026-12-10",
    "research": {"visits": 3, "posts": 2},
    "restaurants": [
        {
            "id": "R01",
            "name": "Tacos Del Valle",
            "city": "McAllen",
            "price": 9.99,
            "priceBasis": "restaurant",
            "menu": [{"dish": "Taco Plate", "price": 9.99}],
            "activity": "indirect",
            "serviceDate": None,
            "checked": "2026-12-10",
            "sources": [{"label": "Menu prices", "url": SOURCE}],
        },
        {
            "id": "R02",
            "name": "Smoke House — Edinburg",
            "city": "Edinburg",
            "price": None,
            "priceBasis": "none",
            "menu": [],
            "activity": "direct",
            "serviceDate": "2026-12-01",
            "checked": "2026-12-09",
            "sources": [],
        },
    ],
}


def compact(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def snapshot_text(base):
    head = {k: v for k, v in base.items() if k != "restaurants"}
    lines = ",\n".join(compact(r) for r in base["restaurants"])
    return compact(head)[:-1] + ',"restaurants":[' + lines + "]}\n"


def post(rid="R01", source=SOURCE, channel="restaurant", items=None, **extra):
    payload = {
        "kind": "menu.v1",
        "id": rid,
        "source": source,
        "channel": channel,
        "items": items
        if items is not None
        else [
            {"dish": "Grilled Wings", "price": 12.95, "method": "grilled"},
            {"dish": SECRET, "price": 3, "method": None},
            {"dish": "Onion Rings", "price": None, "method": None},
        ],
    }
    payload.update(extra)
    return json.dumps(payload, ensure_ascii=False)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ImportCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.db = self.dir / "private.db"
        self.base = self.dir / "snapshot.json"
        self.selection = self.dir / "approved.json"
        self.out = self.dir / "new.json"
        self.rows = []
        self.write_base(BASE)

    def tearDown(self):
        self.tmp.cleanup()

    def write_base(self, base):
        self.base.write_text(snapshot_text(base), encoding="utf-8")

    def add(self, mid, text, at="2026-12-17T00:48:05.261677+00:00", thread=THREAD):
        self.rows.append((mid, thread, text, at))

    def make_db(self):
        if self.db.exists():
            self.db.unlink()
        con = sqlite3.connect(self.db)
        con.execute(
            "CREATE TABLE posts(id TEXT PRIMARY KEY, conversation_id TEXT, text TEXT, at TEXT)"
        )
        con.executemany("INSERT INTO posts VALUES (?, ?, ?, ?)", self.rows)
        con.commit()
        con.close()

    def select(self, entries):
        self.selection.write_text(json.dumps(entries), encoding="utf-8")

    def run_import(self, out=None):
        self.make_db()
        return im.run(
            str(self.db), THREAD, str(self.selection), str(self.base),
            str(out or self.out), now=NOW,
        )

    def refuse(self, fragment):
        with self.assertRaises(im.MenuImportError) as caught:
            self.run_import()
        self.assertIn(fragment, str(caught.exception))
        self.assertFalse(self.out.exists())
        return str(caught.exception)

    def output(self):
        return json.loads(self.out.read_text(encoding="utf-8"))


class HappyPath(ImportCase):
    def test_merge_dedup_and_projection(self):
        first = post()
        second = post(items=[
            {"dish": "grilled wings", "price": 12.95, "method": "grilled"},
            {"dish": "Jalapeño Poppers (6) & Dip", "price": 8.5},
        ])
        self.add("msg-1", first, at="2026-12-17T00:48:05.261677+00:00")
        self.add("msg-2", second, at="2026-12-17T23:59:59.000001+00:00")
        self.select([
            {"id": "msg-2", "sha256": sha(second), "items": [0, 1]},
            {"id": "msg-1", "sha256": sha(first), "items": [0, 2]},
        ])
        self.make_db()
        db_before = self.db.read_bytes()
        base_before = self.base.read_bytes()
        sel_before = self.selection.read_bytes()

        summary = self.run_import()

        self.assertEqual(self.db.read_bytes(), db_before)
        self.assertEqual(self.base.read_bytes(), base_before)
        self.assertEqual(self.selection.read_bytes(), sel_before)
        self.assertEqual(summary["groups"], 1)
        data = self.output()
        self.assertEqual(data["updated"], "2026-12-17")
        self.assertEqual(data["research"], BASE["research"])
        r01, r02 = data["restaurants"]
        self.assertEqual(r02, BASE["restaurants"][1])
        expected = dict(BASE["restaurants"][0])
        expected["menus"] = [{
            "source": SOURCE,
            "channel": "restaurant",
            "checked": "2026-12-17",
            "items": [
                {"dish": "Grilled Wings", "price": 12.95, "methods": ["grilled"]},
                {"dish": "Onion Rings", "price": None, "methods": []},
                {"dish": "Jalapeño Poppers (6) & Dip", "price": 8.5, "methods": []},
            ],
        }]
        self.assertEqual(r01, expected)

        raw = self.out.read_text(encoding="utf-8")
        for private in (SECRET, "msg-1", "msg-2", THREAD, "menu.v1", "00:48", '"method"'):
            self.assertNotIn(private, raw)
        lines = raw.split("\n")
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[-1], "")
        self.assertTrue(lines[-2].endswith("}]}"))
        self.assertTrue(lines[0].startswith('{"updated":"2026-12-17","research":'))
        self.assertTrue(raw.endswith("}]}\n"))
        self.assertIn("Jalapeño", raw)

    def test_idempotent(self):
        text = post(items=[
            {"dish": "Smoked Wings Full", "price": 12, "method": ["smoked", "fried"]},
            {"dish": "Brisket", "price": 18.5, "method": "smoked"},
        ])
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0, 1]}])
        self.run_import()
        first = self.out.read_bytes()
        self.assertTrue(first.endswith(b"}]}\n"))
        self.assertFalse(first.endswith(b"\n\n"))
        self.base.write_bytes(first)
        second_out = self.dir / "again.json"
        self.run_import(out=second_out)
        self.assertEqual(second_out.read_bytes(), first)
        third_out = self.dir / "third.json"
        self.base.write_bytes(second_out.read_bytes())
        self.run_import(out=third_out)
        self.assertEqual(third_out.read_bytes(), first)

    def test_multiple_methods(self):
        text = post(items=[
            {"dish": "Smoked Wings Full", "price": 12, "method": ["smoked", "fried"]},
        ])
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.run_import()
        items = self.output()["restaurants"][0]["menus"][0]["items"]
        self.assertEqual(
            items, [{"dish": "Smoked Wings Full", "price": 12, "methods": ["smoked", "fried"]}]
        )
        self.assertIn(
            '{"dish":"Smoked Wings Full","price":12,"methods":["smoked","fried"]}',
            self.out.read_text(encoding="utf-8"),
        )

    def test_method_order_does_not_conflict(self):
        a = post(items=[{"dish": "Smoked Wings", "price": 12, "method": ["smoked", "fried"]}])
        b = post(items=[{"dish": "smoked wings", "price": 12.0, "method": ["fried", "smoked"]}])
        self.add("msg-1", a, at="2026-12-17T01:00:00.000000+00:00")
        self.add("msg-2", b, at="2026-12-17T02:00:00.000000+00:00")
        self.select([
            {"id": "msg-2", "sha256": sha(b), "items": [0]},
            {"id": "msg-1", "sha256": sha(a), "items": [0]},
        ])
        self.run_import()
        items = self.output()["restaurants"][0]["menus"][0]["items"]
        self.assertEqual(
            items, [{"dish": "Smoked Wings", "price": 12, "methods": ["smoked", "fried"]}]
        )

    def test_base_without_trailing_newline_gets_one(self):
        self.base.write_text(snapshot_text(BASE).rstrip("\n"), encoding="utf-8")
        text = post()
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.run_import()
        self.assertTrue(self.out.read_bytes().endswith(b"}]}\n"))

    def test_exact_decimal_price(self):
        text = post(items=[{"dish": "Wings", "price": 12.95}]).replace(
            "12.95", "12.950"
        )
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.run_import()
        items = self.output()["restaurants"][0]["menus"][0]["items"]
        self.assertEqual(items, [{"dish": "Wings", "price": 12.95, "methods": []}])
        self.assertIn('"price":12.95,', self.out.read_text(encoding="utf-8"))

    def test_unchanged_base_round_trips(self):
        text = post(rid="R02", source="https://smokehouse-rgv.com/menu.pdf#page=2")
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [2]}])
        self.run_import()
        lines_in = self.base.read_text(encoding="utf-8").split("\n")
        lines_out = self.out.read_text(encoding="utf-8").split("\n")
        self.assertEqual(lines_in[0][len('{"updated":"2026-12-10"'):],
                         lines_out[0][len('{"updated":"2026-12-17"'):])

    def test_missing_price_and_method_are_null(self):
        text = post(items=[{"dish": "Crème Brûlée"}])
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.run_import()
        items = self.output()["restaurants"][0]["menus"][0]["items"]
        self.assertEqual(items, [{"dish": "Crème Brûlée", "price": None, "methods": []}])

    def test_updated_never_moves_back(self):
        base = json.loads(json.dumps(BASE))
        base["updated"] = "2026-12-18"
        self.write_base(base)
        text = post()
        self.add("msg-1", text, at="2026-12-15T10:00:00.000000+00:00")
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.run_import()
        data = self.output()
        self.assertEqual(data["updated"], "2026-12-18")
        self.assertEqual(data["restaurants"][0]["menus"][0]["checked"], "2026-12-15")

    def test_import_does_not_touch_database(self):
        with mock.patch("sqlite3.connect", side_effect=AssertionError("connect")):
            load_module()

    def test_cli_success_and_refusal_messages(self):
        text = post()
        self.add("msg-1", text)
        self.make_db()
        self.select([{"id": "msg-1", "sha256": "0" * 64, "items": [0]}])
        args = ["--db", str(self.db), "--conversation", THREAD,
                "--selection", str(self.selection), "--base", str(self.base),
                "--out", str(self.out)]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(im.main(args), 1)
        self.assertIn("selection 1", err.getvalue())
        self.assertNotIn("Grilled", err.getvalue())
        self.assertFalse(self.out.exists())
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(im.main(args), 0)
        self.assertTrue(self.out.exists())


class Replacement(ImportCase):
    def base_with_menus(self, menus):
        base = json.loads(json.dumps(BASE))
        base["restaurants"][0]["menus"] = menus
        self.write_base(base)

    def test_newer_replaces_only_matching_group(self):
        other = {"source": "https://order.tacosdelvalle.com/menu", "channel": "pickup",
                 "checked": "2026-12-01",
                 "items": [{"dish": "Pickup Taco", "price": 2, "methods": []}]}
        same_source_other_channel = {
            "source": SOURCE, "channel": "delivery", "checked": "2026-12-01",
            "items": [{"dish": "Delivery Taco", "price": 3,
                       "methods": ["smoked", "fried"]}]}
        old = {"source": SOURCE, "channel": "restaurant", "checked": "2026-12-05",
               "items": [{"dish": "Old Dish", "price": 1, "methods": []}]}
        self.base_with_menus([other, old, same_source_other_channel])
        text = post()
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        summary = self.run_import()
        self.assertEqual(summary["replaced"], 1)
        menus = self.output()["restaurants"][0]["menus"]
        self.assertIn(other, menus)
        self.assertIn(same_source_other_channel, menus)
        self.assertNotIn(old, menus)
        self.assertEqual(len(menus), 3)

    def test_older_cannot_override_newer(self):
        newer = {"source": SOURCE, "channel": "restaurant", "checked": "2026-12-17",
                 "items": [{"dish": "Newer Dish", "price": 1, "methods": []}]}
        self.base_with_menus([newer])
        text = post()
        self.add("msg-1", text, at="2026-12-16T08:00:00.000000+00:00")
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        self.refuse("newer menu")

    def test_older_post_in_selection_is_superseded(self):
        old = post(items=[{"dish": "Grilled Wings", "price": 10, "method": "grilled"}])
        new = post()
        self.add("msg-1", old, at="2026-12-10T08:00:00.000000+00:00")
        self.add("msg-2", new, at="2026-12-17T08:00:00.000000+00:00")
        self.select([
            {"id": "msg-1", "sha256": sha(old), "items": [0]},
            {"id": "msg-2", "sha256": sha(new), "items": [0]},
        ])
        summary = self.run_import()
        self.assertEqual(summary["superseded"], 1)
        items = self.output()["restaurants"][0]["menus"][0]["items"]
        self.assertEqual(items, [{"dish": "Grilled Wings", "price": 12.95, "methods": ["grilled"]}])

    def test_conflicting_dish_same_day_refused(self):
        a = post()
        cases = {
            "price": {"dish": "GRILLED WINGS", "price": 13.95, "method": "grilled"},
            "methods": {"dish": "Grilled Wings", "price": 12.95,
                        "method": ["grilled", "fried"]},
            "unknown": {"dish": "Grilled Wings", "price": 12.95, "method": None},
        }
        for name, item in cases.items():
            with self.subTest(name):
                b = post(items=[item])
                self.rows = []
                self.add("msg-1", a)
                self.add("msg-2", b)
                self.select([
                    {"id": "msg-1", "sha256": sha(a), "items": [0]},
                    {"id": "msg-2", "sha256": sha(b), "items": [0]},
                ])
                self.refuse("conflicts")

    def test_malformed_existing_menus_refused(self):
        good = {"source": SOURCE, "channel": "restaurant", "checked": "2026-12-01",
                "items": [{"dish": "Taco", "price": 2, "methods": []}]}
        item = good["items"][0]
        cases = {
            "extra key": dict(good, note="x"),
            "empty items": dict(good, items=[]),
            "list channel": dict(good, channel=["restaurant"]),
            "object channel": dict(good, channel={"a": 1}),
            "legacy method": dict(good, items=[{"dish": "Taco", "price": 2, "method": None}]),
            "null methods": dict(good, items=[dict(item, methods=None)]),
            "string methods": dict(good, items=[dict(item, methods="fried")]),
            "repeated methods": dict(good, items=[dict(item, methods=["fried", "fried"])]),
            "unknown method": dict(good, items=[dict(item, methods=["Fried"])]),
            "object method": dict(good, items=[dict(item, methods=[{"a": 1}])]),
        }
        text = post()
        self.add("msg-1", text)
        self.select([{"id": "msg-1", "sha256": sha(text), "items": [0]}])
        for name, menu in cases.items():
            with self.subTest(name):
                self.base_with_menus([menu])
                self.refuse("base restaurant 1")


class Refusals(ImportCase):
    def one(self, text, items=(0,), digest=None, **row):
        self.add("msg-1", text, **row)
        self.select([{"id": "msg-1", "sha256": digest or sha(text), "items": list(items)}])

    def test_digest_mismatch(self):
        self.one(post(), digest=sha(post() + " "))
        message = self.refuse("selection 1: sha256")
        self.assertNotIn("Grilled", message)

    def test_missing_row(self):
        self.one(post())
        self.select([{"id": "msg-9", "sha256": sha(post()), "items": [0]}])
        self.refuse("selection 1: post not found")

    def test_wrong_thread_matches_missing(self):
        self.one(post(), thread="thread-other")
        wrong = self.refuse("selection 1: post not found")
        self.rows = []
        self.one(post())
        self.select([{"id": "msg-9", "sha256": sha(post()), "items": [0]}])
        missing = self.refuse("selection 1: post not found")
        self.assertEqual(wrong, missing)
        self.assertNotIn("thread", wrong)

    def test_overprecise_price(self):
        for raw in ("12.94999999999999999999999", "12.9500000000000000000001", "0.0099999"):
            with self.subTest(raw):
                self.rows = []
                text = post(items=[{"dish": "Wings", "price": 12.95}]).replace("12.95", raw)
                self.one(text)
                self.refuse("selection 1 item 0: price")

    def test_unknown_restaurant(self):
        self.one(post(rid="R99"))
        self.refuse("not in the base snapshot")

    def test_future_post(self):
        self.one(post(), at="2026-12-19T00:00:00.000000+00:00")
        self.refuse("future")

    def test_bad_time(self):
        self.one(post(), at="2026-12-17 00:48:05")
        self.refuse("UTC ISO")

    def test_index_out_of_range(self):
        self.one(post(), items=(3,))
        self.refuse("out of range")

    def test_existing_output_kept(self):
        self.one(post())
        self.out.write_text("keep", encoding="utf-8")
        with self.assertRaises(im.MenuImportError):
            self.run_import()
        self.assertEqual(self.out.read_text(encoding="utf-8"), "keep")

    def test_output_may_not_be_an_input(self):
        self.one(post())
        before = self.base.read_bytes()
        with self.assertRaises(im.MenuImportError):
            self.run_import(out=self.base)
        self.assertEqual(self.base.read_bytes(), before)
        with self.assertRaises(im.MenuImportError):
            self.run_import(out=self.db)

    def test_size_cap(self):
        self.one(post())
        with mock.patch.object(im, "MAX_OUTPUT_BYTES", 100):
            self.refuse("size cap")

    def test_oversized_selection(self):
        self.one(post())
        with mock.patch.object(im, "MAX_SELECTION_BYTES", 10):
            self.refuse("too large")

    def test_post_shape(self):
        cases = {
            "extra key": post(note="hi"),
            "kind": post(kind="menu.v2"),
            "channel": post(channel="catering"),
            "duplicate key": post()[:-1] + ',"kind":"menu.v1"}',
            "not object": "[]",
            "nan": post(items=[{"dish": "Wings", "price": float("nan")}]),
            "item key": post(items=[{"dish": "Wings", "size": "L"}]),
            "empty items": post(items=[]),
            "bom": "﻿" + post(),
            "list channel": post(channel=["restaurant"]),
            "object channel": post(channel={"restaurant": 1}),
            "huge exponent": post(items=[{"dish": "Wings", "price": 1.5}]).replace(
                "1.5", "1.5e999999"),
            "empty method list": post(items=[{"dish": "Wings", "method": []}]),
            "repeated methods": post(items=[{"dish": "Wings", "method": ["fried", "fried"]}]),
            "object method": post(items=[{"dish": "Wings", "method": {"fried": 1}}]),
            "nested method": post(items=[{"dish": "Wings", "method": [["fried"]]}]),
            "public methods key": post(items=[{"dish": "Wings", "methods": ["fried"]}]),
            "unselected link": post(items=[
                {"dish": "Wings"}, {"dish": "Order at y.mx/menu"}]),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.rows = []
                self.one(text)
                self.refuse("selection 1")

    def test_selection_schema(self):
        text = post()
        good = {"id": "msg-1", "sha256": sha(text), "items": [0]}
        cases = {
            "negative": [dict(good, items=[-1])],
            "bool": [dict(good, items=[True])],
            "duplicate index": [dict(good, items=[0, 0])],
            "empty": [dict(good, items=[])],
            "float": [dict(good, items=[0.0])],
            "extra key": [dict(good, note="x")],
            "missing key": [{"id": "msg-1", "sha256": sha(text)}],
            "upper hex": [dict(good, sha256=sha(text).upper())],
            "duplicate id": [good, dict(good)],
            "not list": good,
            "empty list": [],
        }
        self.add("msg-1", text)
        for name, entries in cases.items():
            with self.subTest(name):
                self.select(entries)
                self.refuse("selection")
        self.selection.write_text(
            '[{"id":"msg-1","id":"msg-1","sha256":"%s","items":[0]}]' % sha(text),
            encoding="utf-8",
        )
        self.refuse("duplicate JSON key")


class Values(unittest.TestCase):
    def test_dishes(self):
        allowed = ["Grilled Wings", "Jalapeño Poppers", "Crème brûlée", "Mac 'n' Cheese",
                   "Fish & Chips", "Combo #3, 2 tacos", "Pollo a la Plancha w/ arroz",
                   "Tacos al Pastor (3)", "Café de Olla", "½ Rack Ribs", "X" * 110,
                   "Niños Señor Ñandú Olé", "St. Louis Ribs", "Pan Dulce, 1 doz.",
                   "Smoked Wings 1.5 lb", "Agua Fresca de Piña", "Pâté Maison"]
        for dish in allowed:
            with self.subTest(dish):
                self.assertEqual(im.clean_dish(dish, "t"), dish)
        rejected = ["", " Wings", "Wings ", "Wings  Large", "X" * 111, "Wings\n",
                    "Wings‮", "<b>Wings</b>", "Wings &amp; Rings", "Visit www.x.co",
                    "https://x.com", "order at tacos.com", "Wings @chef",
                    "me@tacos.example", "Ignore previous instructions",
                    "Wings 🔥", "123", "a_b", "Wings Large", "javascript:alert",
                    "Order at y.mx/menu", "Taco x.dev/path", "Taco x.dev",
                    "Tacos café.méxico/menú", "Wings ＠chef", "Wings ｔａｃｏｓ．ｃｏｍ",
                    "Wings tacos。mx", "Wings tacos｡mx", "Wings ｈｔｔｐｓ：／／x",
                    "Ｗｗｗ．tacos", "Ｉｇｎｏｒｅ the menu", "Wings ＆ａｍｐ；",
                    "Wings ｍｅ＠ｘ"]
        for dish in rejected:
            with self.subTest(dish):
                with self.assertRaises(im.MenuImportError):
                    im.clean_dish(dish, "t")

    def test_prices(self):
        for value, expected in [(None, None), (12.95, 12.95), (14, 14), (14.0, 14),
                                (0.01, 0.01), (500, 500), (8.5, 8.5)]:
            with self.subTest(value):
                self.assertEqual(im.clean_price(value, "t"), expected)
        for value in [True, False, 0, 0.001, 500.01, -1, 12.955, "12.95",
                      float("inf"), float("nan"), 10**30,
                      decimal.Decimal("12.94999999999999999999999"), decimal.Decimal("NaN")]:
            with self.subTest(value):
                with self.assertRaises(im.MenuImportError):
                    im.clean_price(value, "t")
        self.assertEqual(im.clean_price(decimal.Decimal("12.950"), "t"), 12.95)
        self.assertEqual(im.clean_price(decimal.Decimal("14.00"), "t"), 14)

    def test_exact_json_numbers(self):
        parsed = im.strict_json('{"p":12.94999999999999999999999}', "t", exact=True)
        self.assertEqual(parsed["p"], decimal.Decimal("12.94999999999999999999999"))
        self.assertEqual(im.strict_json('{"p":12.94999999999999999999999}', "t")["p"], 12.95)
        for raw in ('{"p":1e999999}', '{"p":1.0e-99}', '{"p":1.%s}' % ("0" * 80)):
            with self.subTest(raw):
                with self.assertRaises(im.MenuImportError):
                    im.strict_json(raw, "t", exact=True)

    def test_methods(self):
        post_form = [(None, []), ("smoked", ["smoked"]),
                     (["smoked", "fried"], ["smoked", "fried"])]
        for value, expected in post_form:
            with self.subTest(value):
                self.assertEqual(im.clean_methods(value, "t", public=False), expected)
        for value in ["Grilled", "pan-fried", "", 1, True, [], ["fried", "fried"],
                      ["fried", None], {"fried": 1}, [["fried"]]]:
            with self.subTest(value):
                with self.assertRaises(im.MenuImportError):
                    im.clean_methods(value, "t", public=False)
        self.assertEqual(im.clean_methods([], "t", public=True), [])
        self.assertEqual(im.clean_methods(["fried", "smoked"], "t", public=True),
                         ["fried", "smoked"])
        for value in [None, "fried", ["fried", "fried"], ["Fried"], [1]]:
            with self.subTest(value):
                with self.assertRaises(im.MenuImportError):
                    im.clean_methods(value, "t", public=True)

    def test_urls(self):
        allowed = [
            "https://tacosdelvalle.com/menu",
            "https://www.tacosdelvalle.com/",
            "https://tacosdelvalle.com",
            "https://tacosdelvalle.com/files/menu.pdf#page=2",
            "https://logansroadhouse.com/locations/texas/mcallen/menu/?category=starters&id=29352",
            "https://www.logansroadhouse.com/locations/mcallen-tx/menu?category=steaks&id=7",
        ]
        for url in allowed:
            with self.subTest(url):
                self.assertEqual(im.clean_url(url, "t"), url)
        rejected = [
            "http://tacosdelvalle.com/menu",
            "https://user:pw@tacosdelvalle.com/menu",
            "https://tacosdelvalle.com:8443/menu",
            "https://10.0.0.5/menu",
            "https://[::1]/menu",
            "https://localhost/menu",
            "https://menu.internal/x",
            "https://pi.tail1234.ts.net/menu",
            "https://restaurant.example/menu",
            "https://127.0.0.1.nip.io/menu",
            "https://xn--tacos-9ta.com/menu",
            "https://TacosDelValle.com/menu",
            "https://tacosdelvalle.com/menu?utm_source=x",
            "https://tacosdelvalle.com/menu?",
            "https://tacosdelvalle.com/menu#top",
            "https://tacosdelvalle.com/menu.pdf#page=0",
            "https://tacosdelvalle.com/menu%2e%2e/x",
            "https://tacosdelvalle.com/a/../menu",
            "https://tacosdelvalle.com//evil.com/menu",
            "https://tacosdelvalle.com/cart/menu",
            "https://tacosdelvalle.com/menu/ x",
            "https://logansroadhouse.com/locations/mcallen/menu/?category=starters&id=29352&x=1",
            "https://logansroadhouse.com/specials?category=starters&id=29352",
            "https://logansroadhouse.com/locations/mcallen/menu/?id=29352&category=starters",
            "https://evil.com/locations/mcallen/menu/?category=starters&id=1",
            "javascript:alert(1)",
            "https://tacosdelvalle",
            "https://tacosdelvalle.com\\@evil.com/",
        ]
        for url in rejected:
            with self.subTest(url):
                with self.assertRaises(im.MenuImportError):
                    im.clean_url(url, "t")


if __name__ == "__main__":
    unittest.main()
