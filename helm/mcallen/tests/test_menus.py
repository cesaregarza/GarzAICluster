"""Dish-aware search over the optional menus groups. Run with
python3 -m unittest discover -s helm/mcallen/tests
They use a small fixture, not the published data.json.
"""

import http.client
import importlib.util
import json
import pathlib
import re
import shutil
import tempfile
import threading
import unittest
from urllib.parse import quote

SITE = pathlib.Path(__file__).resolve().parent.parent / "site"
spec = importlib.util.spec_from_file_location("valley_server_menus", SITE / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

ORIGIN = "https://mcallen.garz.ai"


def place(rid, name, city="McAllen", menus=None, menu=(), **extra):
    record = {
        "id": rid,
        "name": name,
        "street": extra.pop("street", "100 Main St"),
        "city": city,
        "cuisine": extra.pop("cuisine", "American"),
        "checked": "2026-12-10",
        "activity": extra.pop("activity", "recent"),
        "serviceDate": "2026-12-01",
        "description": extra.pop("description", ""),
        "food": extra.pop("food", ""),
        "hours": "",
        "price": extra.pop("price", 15),
        "priceBasis": "restaurant",
        "menu": [{"dish": d, "price": p} for d, p in menu],
        "sources": [{"label": "Site", "url": "https://example.com/" + rid}],
    }
    if menus is not None:
        record["menus"] = menus
    record.update(extra)
    return record


def group(source, channel, items, checked="2026-12-18"):
    return {"source": source, "checked": checked, "channel": channel,
            "items": [{"dish": d, "price": p, "methods": m} for d, p, m in items]}


FIXTURE = {
    "updated": "2026-12-18",
    "restaurants": [
        place("wing-barn", "Wing Barn", description="Wing Barn is a sports bar on Nolana.",
              street="200 Nolana Ave", price=18,
              menus=[group("https://wingbarn.example/menu", "restaurant", [
                  ("Classic bone-in wings", 10.99, ["fried"]),
                  ("Cheeseburger", None, []),
              ])],
              menu=[("Classic bone-in wings", 9.99), ("Onion rings", 5)]),
        place("la-brasa", "La Brasa Grill", city="Pharr", cuisine="Mexican",
              menus=[group("https://delivery.example/la-brasa", "delivery", [
                  ("Alitas a la parrilla", 12.5, ["grilled"]),
                  ("Grilled chicken with fried rice", 14, ["grilled"]),
                  ("Wings with fries", None, []),
              ])]),
        place("wingbar", "Wingbar", cuisine="Bar food", food="Cold beer and burgers"),
        place("crispy", "Crispy Corner",
              menus=[group("https://crispy.example/menu", "listing", [("Crispy Fried Wings", 9, [])])]),
        place("mariscos", "Mariscos El Puerto", city="Edinburg", cuisine="Mexican seafood",
              menus=[group("https://mariscos.example/pickup", "pickup", [
                  ("Camarones fritos", 15, ["fried"]),
                  ("Pescado a la plancha", 16, ["grilled"]),
                  ("Wing sauce shrimp basket", 13, ["fried"]),
                  ("Tacos de res", None, []),
              ])]),
        place("taco-uno", "Taquería Uno", cuisine="Mexican", menu=[("Tacos de trompo", 2.5)], price=9),
        place("pollo", "El Pollo Asado", cuisine="Mexican", food="Pollo asado and handmade tortillas"),
        place("messy", "Messy Data Cafe",
              menus=[
                  group("http://insecure.example/menu", "restaurant", [("Fried wings", 8, ["fried"])]),
                  {"source": "https://messy.example/menu", "checked": "Dec 2026", "channel": "phone",
                   "items": [{"dish": "Air fried wings", "price": "12", "methods": ["air-fried"]},
                             {"dish": "  ", "price": 3, "methods": ["fried"]},
                             "Fried pickles",
                             {"dish": "Legacy fried wings", "price": 8, "method": "fried"},
                             {"dish": "Smoked brisket", "price": True,
                              "methods": ["smoked", "smoked", 7, {"x": 1}, ["fried"]]}]},
                  "not a group",
              ]),
        place("wide", "Wide Menu Diner",
              menus=[group("https://wide.example/menu", "restaurant",
                           [("Fried chicken plate %d" % i, 10 + i, ["fried"]) for i in range(5)])]),
        # The official menu says the smoked wings are also deep fried.
        place("reynas", "Reyna's BBQ", city="Edinburg", street="500 Closner Blvd",
              menus=[group("https://reynas.example/menu", "restaurant", [
                  ("Smoked Wings Full", 12, ["smoked", "fried"]),
                  ("Smoked Wings", 7, []),  # the name alone never sets a method
                  ("Brisket Burger", 11, []),
                  ("Chicken Sandwich", 9, []),
              ])]),
        place("drip", "Drip Spot", city="Weslaco",
              menus=[group("https://drip.example/menu", "restaurant", [
                  ("Wingz Drip (6 wings)", 13, ["fried"]),
                  ("Wing Sauce Tenders", 9, ["fried"]),
              ])]),
        place("combo", "Combo Kitchen", city="Mission",
              menus=[group("https://combo.example/menu", "pickup", [
                  ("Grilled Fish / Wings Combo", 15, ["grilled"]),
                  ("Grilled Chicken over Fried Rice", 14, ["grilled"]),
                  ("Lemon Pepper Wings with Fries", 11, ["fried"]),
                  ("1/2 Fried Chicken", 8, ["fried"]),
              ])]),
        place("spud", "Spud Hut", city="Mission",
              menus=[group("https://spud.example/menu", "restaurant", [
                  ("Loaded Baked Potato", 6, ["baked"]),
                  ("Papas con chorizo", 5, []),
                  ("Classic Burger", 8, []),
              ])]),
        place("cocina", "Cocina Norte", city="Edinburg", cuisine="Mexican",
              description="Steak plates and enchiladas verdes.",
              menus=[group("https://cocina.example/menu", "restaurant", [
                  ("Steak Bowl", 12, []),
                  ("Enchiladas Suizas", 10, []),
              ])]),
        place("shack", "Smoked Wing Shack"),  # a name and nothing else
        # Names that hold a cooking method word.
        place("kiri", "Kiri Kiri Korean Fried Chicken",
              menus=[group("https://kiri.example/menu", "restaurant", [("Korean Fried Chicken", 12, ["fried"])])]),
        place("cruda", "Sr. Cruda Ceviche & Micheladas"),
        place("semper", "Semper Fried",
              menus=[group("https://semper.example/menu", "restaurant", [
                  ("Semper Fried Chicken", 10, ["fried"]),
                  ("Fried Pickles", 6, ["fried"]),
              ])]),
        place("name-fried-wings", "Fried Wings"),  # names only, no menu
        place("name-grilled-chicken", "Grilled Chicken"),
    ],
}
FIXTURE_BYTES = json.dumps(FIXTURE, ensure_ascii=False).encode()
FRIED_WINGS = {"wing-barn", "reynas", "drip", "combo"}
WINGS = {"wing-barn", "la-brasa", "crispy", "messy", "reynas", "drip", "combo"}


class MenuSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        root = pathlib.Path(cls.tmp)
        for name in ("index.html", "app.js", "style.css", "favicon.svg"):
            shutil.copy(SITE / name, root / name)
        (root / "data.json").write_bytes(FIXTURE_BYTES)
        cls.httpd = server.make_server(str(root), "127.0.0.1", 0, ORIGIN, [ORIGIN])
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        shutil.rmtree(cls.tmp)

    def get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def route(self, q):
        resp, data = self.get("/api/search?q=" + quote(q))
        self.assertEqual(resp.status, 200, q)
        return json.loads(data)

    def call(self, name, arguments):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", "/mcp", body, {"Content-Type": "application/json"})
        reply = json.loads(conn.getresponse().read())
        conn.close()
        result = reply["result"]
        self.assertFalse(result["isError"], result)
        return result["structuredContent"]

    def ids(self, q, **args):
        data = self.call("search_restaurants", {"query": q, "limit": 15, **args})
        return [r["id"] for r in data["results"]]

    def hits(self, q, rid):
        data = self.call("search_restaurants", {"query": q, "limit": 15})
        found = {r["id"]: r for r in data["results"]}
        self.assertIn(rid, found, q)
        return [(m["dish"], m["methods"]) for m in found[rid]["matches"]]

    # -- methods and the same dish -------------------------------------------

    def test_fried_wings_in_both_languages(self):
        for q in ("fried wings", "deep-fried chicken wings", "alitas fritas", "Alitas Fritas", "fried wing"):
            self.assertEqual(set(self.ids(q)), FRIED_WINGS, q)
        results = self.call("search_restaurants", {"query": "fried wings"})["results"]
        data = next(r for r in results if r["id"] == "wing-barn")
        self.assertEqual(data["matches"], [{
            "dish": "Classic bone-in wings", "price": 10.99, "methods": ["fried"], "channel": "restaurant",
            "source": "https://wingbarn.example/menu", "checked": "2026-12-18", "kind": "menu"}])
        self.assertEqual(data["matchCount"], 1)
        self.assertEqual(data["price"], 18)  # the meal estimate stays its own field

    def test_grilled_wings_in_both_languages(self):
        for q in ("grilled wings", "alitas a la parrilla", "alitas a la brasa", "grilled chicken wings"):
            self.assertEqual(self.ids(q), ["la-brasa"], q)
            self.assertEqual(self.hits(q, "la-brasa"), [("Alitas a la parrilla", ["grilled"])], q)

    def test_side_dishes_never_lend_a_method(self):
        self.assertEqual(self.ids("fried rice"), [])
        self.assertEqual(self.ids("grilled rice"), [])
        self.assertNotIn("la-brasa", self.ids("fried chicken"))
        self.assertEqual(self.hits("grilled chicken", "la-brasa"),
                         [("Alitas a la parrilla", ["grilled"]), ("Grilled chicken with fried rice", ["grilled"])])
        # 'Wings with fries' has no stated method, so neither fried nor grilled claims it.
        self.assertNotIn(("Wings with fries", ["fried"]), self.hits("wings", "la-brasa"))
        self.assertIn(("Wings with fries", []), self.hits("wings", "la-brasa"))

    def test_method_sits_on_the_main_food(self):
        # A slash or 'over' starts a second dish or a side, which never takes the method.
        self.assertNotIn("combo", self.ids("grilled wings"))
        self.assertNotIn("combo", self.ids("grilled chicken wings"))
        self.assertNotIn("combo", self.ids("grilled rice"))
        self.assertEqual(self.hits("grilled fish", "combo"), [("Grilled Fish / Wings Combo", ["grilled"])])
        self.assertEqual(self.hits("grilled chicken", "combo"), [("Grilled Chicken over Fried Rice", ["grilled"])])
        # 'with fries' is a side: fried wings yes, fried fries no.
        self.assertEqual(self.hits("fried wings", "combo"), [("Lemon Pepper Wings with Fries", ["fried"])])
        self.assertEqual(self.ids("fried fries"), [])
        # A fraction is not a slash between dishes.
        self.assertEqual(self.hits("fried chicken", "combo"),
                         [("Lemon Pepper Wings with Fries", ["fried"]), ("1/2 Fried Chicken", ["fried"])])
        self.assertEqual(server.dish_head("1/2 fried chicken"), ["1", "2", "fried", "chicken"])
        self.assertEqual(server.dish_head("grilled fish / wings combo"), ["grilled", "fish"])
        self.assertEqual(server.dish_head("chicken on a bed of rice"), ["chicken"])

    def test_wingz_and_counts(self):
        for q in ("fried wings", "alitas fritas", "fried wingz"):
            self.assertIn("drip", self.ids(q), q)
            self.assertEqual(self.hits(q, "drip"), [("Wingz Drip (6 wings)", ["fried"])], q)
        self.assertEqual(server.dish_head("wingz drip (6 wings)"), ["wingz", "drip", "6", "wings"])
        self.assertEqual(server.dish_head("combo #3 (10 wings) with fries"), ["combo", "3", "10", "wings"])

    def test_name_never_stands_in_for_a_method(self):
        self.assertEqual(self.ids("smoked wing shack"), ["shack"])  # the exact full name
        self.assertEqual(self.hits("smoked wing shack", "shack"), [])
        # Only Reyna's real smoked wing item matches; the shack's name is no evidence.
        self.assertEqual(self.ids("smoked wing"), ["reynas"])
        self.assertEqual(self.ids("wing shack"), ["shack"])
        self.assertNotIn("shack", self.ids("smoked wings"))

    def test_exact_full_name_with_a_method_word(self):
        for q, rid in (("Kiri Kiri Korean Fried Chicken", "kiri"), ("kiri kiri korean fried chicken", "kiri"),
                       ("Sr. Cruda Ceviche & Micheladas", "cruda"), ("sr cruda ceviche micheladas", "cruda"),
                       ("Semper Fried", "semper"), ("semper-fried", "semper")):
            self.assertIn(rid, self.ids(q), q)
            self.assertIn(rid, self.route(q)["ids"], q)
        # Zero attributed matches unless an item really matches the query.
        for q, rid in (("Kiri Kiri Korean Fried Chicken", "kiri"), ("Sr. Cruda Ceviche & Micheladas", "cruda")):
            data = self.call("search_restaurants", {"query": q, "limit": 15})
            found = next(r for r in data["results"] if r["id"] == rid)
            self.assertEqual((found["matches"], found["matchCount"]), ([], 0), q)
            self.assertNotIn(rid, self.route(q)["matches"], q)
        self.assertEqual(self.hits("Semper Fried", "semper"), [("Semper Fried Chicken", ["fried"])])
        # A partial name with a method phrase is still no evidence.
        for q in ("kiri kiri fried chicken", "kiri fried", "korean fried kiri", "sr cruda", "cruda ceviche",
                  "cruda micheladas", "sr. cruda ceviche", "kiri kiri korean fried chicken mcallen"):
            for rid in ("kiri", "cruda", "semper"):
                self.assertNotIn(rid, self.ids(q), q)
        # A name made only of method and food words never matches on the name alone.
        for q in ("Fried Wings", "fried wings", "Grilled Chicken", "grilled chicken"):
            ids = self.ids(q)
            self.assertNotIn("name-fried-wings", ids, q)
            self.assertNotIn("name-grilled-chicken", ids, q)

    def test_exact_full_title_with_a_stated_method(self):
        guide = server.Guide({"restaurants": [
            place("dumpling", "Dumpling Den", menus=[group("https://dumpling.example/menu", "restaurant", [
                ("Fried Pork Dumplings (Pot Sticker) (6 pieces)", 9, ["fried"]),
                ("Crispy Fried Wings", 9, []),
                ("Fried Chicken (with wings)", 10, ["fried"]),
                ("Grilled chicken and fried wings", 12, ["grilled"]),
            ])]),
        ]}, ORIGIN)

        def hits(q):
            return [it["dish"] for _, found in guide.find(q) for it in found]

        title = "Fried Pork Dumplings (Pot Sticker) (6 pieces)"
        for q in (title, title.lower(), "fried pork dumplings pot sticker 6 pieces"):
            self.assertEqual(hits(q), [title], q)
        # Anything short of the entire title, in order, keeps the main-head rule.
        for q in ("fried pot sticker", "fried pork dumplings pot sticker", "fried 6 pieces",
                  "pork dumplings pot sticker 6 pieces fried"):
            self.assertNotIn(title, hits(q), q)
        self.assertNotIn(title, hits("grilled pork dumplings pot sticker 6 pieces"))
        # A full title with no stated method never passes a method query.
        self.assertEqual(hits("crispy fried wings"), [])
        # Words from a side or second dish never make fried wings.
        self.assertEqual(hits("fried wings"), [])
        self.assertEqual(hits("fried chicken wings"), [])

    def test_unknown_method_is_never_claimed(self):
        # The dish name says fried but its source states no method.
        self.assertNotIn("crispy", self.ids("fried wings"))
        self.assertEqual(self.hits("wings", "crispy"), [("Crispy Fried Wings", [])])
        self.assertNotIn("wing-barn", self.ids("grilled burger"))
        self.assertNotIn("wing-barn", self.ids("fried burger"))
        self.assertEqual(self.hits("cheeseburger", "wing-barn"), [("Cheeseburger", [])])

    def test_dual_methods_match_as_a_subset(self):
        both = [("Smoked Wings Full", ["smoked", "fried"])]
        for q in ("fried wings", "smoked wings", "smoked fried wings", "alitas ahumadas fritas"):
            self.assertIn("reynas", self.ids(q), q)
            # 'Smoked Wings' has methods [] and never matches on its name.
            self.assertEqual(self.hits(q, "reynas"), both, q)
        self.assertEqual(self.ids("smoked wings"), ["reynas"])
        self.assertEqual(self.ids("smoked fried wings"), ["reynas"])
        self.assertNotIn("reynas", self.ids("grilled wings"))
        self.assertEqual(self.ids("fried grilled wings"), [])
        self.assertIn(("Smoked Wings", []), self.hits("wings", "reynas"))
        rec = self.call("get_restaurant", {"id": "reynas"})["restaurant"]
        self.assertEqual(rec["menus"][0]["items"][0],
                         {"dish": "Smoked Wings Full", "price": 12, "methods": ["smoked", "fried"]})
        # One canonical public shape, no singular field anywhere.
        for q in ("fried wings", "trompo", "wings"):
            self.assertNotIn('"method"', json.dumps(self.route(q)), q)
            self.assertNotIn('"method"', json.dumps(self.call("search_restaurants", {"query": q})), q)

    def test_no_false_wing_hits(self):
        wings = self.ids("wings")
        self.assertEqual(set(wings), WINGS)
        self.assertNotIn("wingbar", wings)  # 'wing' inside a word
        self.assertNotIn("mariscos", wings)  # 'wing sauce' is a flavor
        self.assertNotIn("shack", wings)  # a name alone
        self.assertNotIn("mariscos", self.ids("fried wings"))
        self.assertNotIn("mariscos", self.ids("alitas"))
        self.assertNotIn(("Wing Sauce Tenders", ["fried"]), self.hits("fried wings", "drip"))
        # A wing bar's name alone is no dish evidence.
        self.assertNotIn("wing-barn", self.ids("grilled wings"))

    def test_bilingual_food_words(self):
        for q in ("fried shrimp", "camarones fritos", "camaron frito", "fried camarón"):
            self.assertEqual(self.ids(q), ["mariscos"], q)
            self.assertIn(("Camarones fritos", ["fried"]), self.hits(q, "mariscos"))
        self.assertEqual(set(self.ids("grilled fish")), {"mariscos", "combo"})
        self.assertEqual(set(self.ids("pescado a la parrilla")), {"mariscos", "combo"})
        self.assertEqual(self.hits("beef tacos", "mariscos"), [("Tacos de res", [])])
        self.assertEqual(self.hits("tacos de res", "mariscos"), [("Tacos de res", [])])
        self.assertIn("pollo", self.ids("chicken"))

    def test_food_words_share_one_dish(self):
        # Shrimp and tacos sit on different dishes at Mariscos.
        self.assertNotIn("mariscos", self.ids("shrimp tacos"))
        self.assertIn("mariscos", self.ids("shrimp"))
        self.assertIn("mariscos", self.ids("tacos"))
        # Words outside the vocabulary follow the same rule: one item or one phrase.
        self.assertEqual(self.ids("steak enchiladas"), [])  # Steak Bowl and Enchiladas Suizas
        self.assertEqual(self.ids("brisket sandwich"), [])  # Brisket Burger and Chicken Sandwich
        self.assertEqual(self.hits("enchiladas suizas", "cocina"), [("Enchiladas Suizas", [])])
        self.assertEqual(self.ids("brisket burger"), ["reynas"])
        self.assertEqual(self.ids("chicken sandwich"), ["reynas"])
        self.assertEqual(self.ids("enchiladas verdes"), ["cocina"])  # one phrase of the description
        # Place words still narrow a dish search.
        self.assertEqual(self.ids("enchiladas edinburg"), ["cocina"])
        self.assertEqual(self.ids("enchiladas pharr"), [])
        self.assertEqual(self.ids("sandwich closner"), ["reynas"])
        self.assertEqual(self.ids("cocina norte edinburg"), ["cocina"])

    def test_narrow_terms_stay_narrow(self):
        self.assertEqual(self.ids("cheeseburger"), ["wing-barn"])  # not Classic Burger
        self.assertNotIn("spud", self.ids("cheeseburgers"))
        self.assertTrue({"wing-barn", "spud", "reynas"} <= set(self.ids("burger")))  # parent finds cheeseburger
        self.assertEqual(set(self.ids("fries")), {"la-brasa", "combo"})  # not plain potatoes
        self.assertEqual(set(self.ids("potato")), {"spud", "la-brasa", "combo"})
        self.assertEqual(self.hits("papas", "spud"), [("Loaded Baked Potato", ["baked"]), ("Papas con chorizo", [])])
        self.assertEqual(self.hits("baked potato", "spud"), [("Loaded Baked Potato", ["baked"])])

    def test_location_words_narrow_a_method_search(self):
        self.assertEqual(self.ids("fried wings mcallen"), ["wing-barn"])
        self.assertEqual(self.ids("fried wings nolana"), ["wing-barn"])
        self.assertEqual(self.ids("fried wings pharr"), [])
        self.assertEqual(self.ids("grilled wings pharr"), ["la-brasa"])

    # -- plain search still works ----------------------------------------------

    def test_names_streets_and_older_dishes(self):
        self.assertEqual(self.ids("wing barn"), ["wing-barn"])
        self.assertEqual(self.ids("wingbar"), ["wingbar"])
        self.assertEqual(self.ids("nolana"), ["wing-barn"])
        self.assertEqual(self.ids("taqueria"), ["taco-uno"])
        self.assertEqual(self.ids("la brasa grill"), ["la-brasa"])
        self.assertEqual(self.ids("el pollo asado"), ["pollo"])
        self.assertEqual(self.ids("seafood"), ["mariscos"])
        data = self.call("search_restaurants", {"query": "trompo"})["results"]
        self.assertEqual([r["id"] for r in data], ["taco-uno"])
        self.assertEqual(data[0]["matches"][0]["kind"], "sample")
        self.assertEqual(data[0]["dishes"], [{"dish": "Tacos de trompo", "price": 2.5}])
        # A described dish counts, and so does a cheeseburger on a checked menu.
        self.assertEqual(set(self.ids("burgers")), {"wingbar", "wing-barn", "spud", "reynas"})
        self.assertEqual(self.ids("sports bar nolana"), ["wing-barn"])
        self.assertEqual(self.ids("tortillas"), ["pollo"])

    def test_filters_and_paging_with_dish_queries(self):
        self.assertEqual(self.ids("wings", city="Pharr"), ["la-brasa"])
        self.assertEqual(self.ids("grilled wings", city="McAllen"), [])
        self.assertEqual(self.ids("fried wings", max_price=10), [])
        self.assertEqual(set(self.ids("fried wings", max_price=20)), FRIED_WINGS)
        self.assertEqual(self.ids("fried wings", city="Weslaco"), ["drip"])
        pages = []
        for offset in range(0, len(WINGS), 2):
            page = self.call("search_restaurants", {"query": "wings", "limit": 2, "offset": offset})
            self.assertEqual(page["total"], len(WINGS))
            self.assertEqual(page["next_offset"], offset + 2 if offset + 2 < len(WINGS) else None)
            pages += [r["id"] for r in page["results"]]
        self.assertEqual(pages, self.ids("wings"))

    # -- the page's query route ------------------------------------------------

    def test_route_agrees_with_mcp(self):
        for q in ("fried wings", "alitas a la parrilla", "wings", "grilled chicken", "trompo",
                  "wing barn", "shrimp tacos", "fried rice", "nolana", "chicken", "Pharr",
                  "smoked fried wings", "steak enchiladas", "fries", "burger", "grilled fish"):
            data = self.route(q)
            self.assertEqual(data["ids"], self.ids(q), q)
            self.assertEqual(data["total"], len(data["ids"]))
            mcp = {r["id"]: r for r in self.call("search_restaurants", {"query": q, "limit": 15})["results"]}
            for rid, hit in data["matches"].items():
                self.assertEqual(hit["items"], mcp[rid]["matches"], q)
                self.assertEqual(hit["count"], mcp[rid]["matchCount"], q)
            self.assertEqual(set(data["matches"]), {rid for rid, r in mcp.items() if r["matches"]}, q)

    def test_route_is_compact_and_bounded(self):
        data = self.route("fried chicken")
        self.assertIn("wide", data["ids"])
        wide = data["matches"]["wide"]
        self.assertEqual((wide["count"], len(wide["items"])), (5, 3))
        self.assertEqual(set(data), {"query", "total", "ids", "matches"})
        self.assertNotIn("name", json.dumps(data))  # ids only, no full records
        resp, _ = self.get("/api/search?q=" + "x" * 201)
        self.assertEqual(resp.status, 400)
        resp, _ = self.get("/api/search?q=a&q=b")
        self.assertEqual(resp.status, 400)
        self.assertEqual(self.route("")["total"], len(FIXTURE["restaurants"]))
        resp, _ = self.get("/api/search?q=wings")
        self.assertEqual(resp.getheader("Cache-Control"), "no-store")

    def test_missing_prices_stay_null(self):
        data = self.route("cheeseburger")
        self.assertEqual(data["matches"]["wing-barn"]["items"][0]["price"], None)
        data = self.route("wings with fries")
        self.assertEqual(data["matches"]["la-brasa"]["items"],
                         [{"dish": "Wings with fries", "price": None, "methods": [], "channel": "delivery",
                           "source": "https://delivery.example/la-brasa", "checked": "2026-12-18", "kind": "menu"}])

    # -- records -----------------------------------------------------------------

    def test_detail_exposes_clean_groups(self):
        rec = self.call("get_restaurant", {"id": "messy"})["restaurant"]
        self.assertEqual(rec["menus"], [{
            "source": "https://messy.example/menu", "checked": None, "channel": None,
            "items": [{"dish": "Air fried wings", "price": None, "methods": []},
                      {"dish": "Legacy fried wings", "price": 8, "methods": []},
                      {"dish": "Smoked brisket", "price": None, "methods": ["smoked"]}]}])
        # Neither the http group, air-fried nor a singular 'method' field counts.
        self.assertNotIn("messy", self.ids("fried wings"))
        self.assertEqual(self.ids("smoked brisket"), ["messy"])
        rec = self.call("get_restaurant", {"id": "wing-barn"})["restaurant"]
        self.assertEqual(rec["menu"], FIXTURE["restaurants"][0]["menu"])  # older samples untouched
        self.assertEqual(rec["price"], 18)

    def test_older_records_unchanged(self):
        rec = self.call("get_restaurant", {"id": "taco-uno"})["restaurant"]
        self.assertNotIn("menus", rec)
        summary = self.call("search_restaurants", {"query": "taqueria"})["results"][0]
        self.assertEqual((summary["menuItems"], summary["matches"], summary["matchCount"]), (0, [], 0))
        self.assertEqual(summary["price"], 9)

    def test_older_sample_duplicates_are_skipped(self):
        data = self.route("wings")
        self.assertEqual([m["kind"] for m in data["matches"]["wing-barn"]["items"]], ["menu"])
        data = self.route("onion rings")
        self.assertEqual(data["matches"]["wing-barn"]["items"][0]["kind"], "sample")


class VocabularyTest(unittest.TestCase):
    def test_query_parsing(self):
        q = server.Query("Deep-fried chicken wings con papas")
        self.assertEqual((q.methods, q.concepts, q.words), ({"fried"}, ["chicken", "wing", "potato"], []))
        q = server.Query("alitas a la brasa")
        self.assertEqual((q.methods, q.concepts), ({"grilled"}, ["wing"]))
        q = server.Query("de la con")
        self.assertTrue(q.empty)

    def test_concepts(self):
        self.assertTrue(server.concept_at("chicken", ["buffalo", "wings"]))
        self.assertFalse(server.concept_at("chicken", ["cauliflower", "wings"]))
        self.assertFalse(server.concept_at("wing", ["wing", "sauce", "fries"]))
        self.assertFalse(server.concept_at("wing", ["wingstop", "combo"]))
        self.assertTrue(server.concept_at("beef", ["carne", "de", "res"]))
        self.assertFalse(server.concept_at("beef", ["tres", "leches"]))
        self.assertTrue(server.concept_at("wing", ["wingz", "drip"]))
        self.assertTrue(server.concept_at("burger", ["cheeseburger"]))
        self.assertFalse(server.concept_at("cheeseburger", ["burger"]))
        self.assertTrue(server.concept_at("potato", ["fries"]))
        self.assertFalse(server.concept_at("fries", ["baked", "potato"]))
        self.assertTrue(server.concept_at("cheese", ["fried", "queso"]))
        self.assertFalse(server.concept_at("cheese", ["fried", "cheesecake"]))
        self.assertTrue(server.concept_at("cheese", ["queso", "dip"]))  # cheese stays the food

    def test_method_pairs_and_alternate_names_in_the_head(self):
        head = server.dish_head
        self.assertEqual(head("smoked & fried wings"), ["smoked", "fried", "wings"])
        self.assertEqual(head("smoked and fried wings"), ["smoked", "fried", "wings"])
        self.assertEqual(head("smoked/fried wings"), ["smoked", "fried", "wings"])
        self.assertEqual(head("smoked & deep fried wings"), ["smoked", "deep", "fried", "wings"])
        self.assertEqual(head("fried chicken and grilled wings"), ["fried", "chicken"])
        self.assertEqual(head("teba yaki (add wings)"), ["teba", "yaki"])
        self.assertEqual(head("teba yaki (choice of wings)"), ["teba", "yaki"])
        self.assertEqual(head("teba yaki (chicken wings)"), ["teba", "yaki", "chicken", "wings"])
        self.assertEqual(head("grilled chicken (with wings)"), ["grilled", "chicken"])
        self.assertEqual(head("grilled chicken (wings)"), ["grilled", "chicken"])
        self.assertEqual(head("teba yaki (side of wings)"), ["teba", "yaki"])
        self.assertEqual(head("house combo (chicken wings)"), ["house", "combo"])
        self.assertEqual(head("wingz drip (6 wings)"), ["wingz", "drip", "6", "wings"])

    def test_pairs_names_and_cheese_in_search(self):
        guide = server.Guide({"restaurants": [
            place("pit", "Pit Stop", menus=[group("https://pit.example/menu", "restaurant", [
                ("Smoked & Fried Wings", 12, ["smoked", "fried"]),
                ("Smoked and Fried Wings", 13, ["smoked", "fried"]),
                ("Fried Chicken and Grilled Wings", 14, ["fried", "grilled"]),
                ("Fried Cheesecake", 6, ["fried"]),
            ])]),
            place("izakaya", "Izakaya Uno", menus=[group("https://izakaya.example/menu", "restaurant", [
                ("Teba Yaki (chicken wings)", 9, ["grilled"]),
                ("Grilled chicken (with wings)", 11, ["grilled"]),
                ("Grilled Fish (side of wings)", 12, ["grilled"]),
                ("Grilled Combo (chicken wings)", 15, ["grilled"]),
                ("Fried Queso", 7, ["fried"]),
                ("Queso Dip", 5, []),
            ])]),
            place("tea", "Teba Yaki Tea House"),
            place("fcc", "Fried Cheese Co"),  # a name and nothing else
        ]}, ORIGIN)

        def hits(q):
            return {r["id"]: [h["dish"] for h in found] for r, found in guide.find(q)}

        both = ["Smoked & Fried Wings", "Smoked and Fried Wings"]
        for q in ("smoked wings", "smoked fried wings", "alitas ahumadas"):
            self.assertEqual(hits(q), {"pit": both}, q)
        self.assertEqual(hits("fried wings"), {"pit": both})
        self.assertEqual(hits("grilled wings"), {"izakaya": ["Teba Yaki (chicken wings)"]})
        self.assertEqual(hits("alitas a la parrilla"), {"izakaya": ["Teba Yaki (chicken wings)"]})
        self.assertEqual(hits("fried cheese"), {"izakaya": ["Fried Queso"]})
        self.assertEqual(hits("cheesecake"), {"pit": ["Fried Cheesecake"]})
        self.assertEqual(hits("queso"), {"izakaya": ["Fried Queso", "Queso Dip"]})
        self.assertEqual(hits("Fried Cheese Co"), {"fcc": []})  # the exact full name
        self.assertEqual(hits("teba yaki tea house"), {"tea": []})  # the full name still finds the place


class MenuFrontendTest(unittest.TestCase):
    def test_page_uses_the_query_route(self):
        js = (SITE / "app.js").read_text()
        self.assertIn('"/api/search?q=" + encodeURIComponent(q)', js)
        self.assertIn("AbortController", js)
        self.assertNotRegex(js, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(")
        self.assertNotRegex(js, r"fetch\((?![\"'`]/)")  # same-origin paths only
        # Items carry a methods array only, shown one badge per method.
        self.assertNotRegex(js, r"\bm\.method\b")
        self.assertIn("methods(m.methods)", js)

    def test_search_is_discoverable(self):
        html = (SITE / "index.html").read_text()
        self.assertRegex(html, r'placeholder="[^"]*[Ff]ried wings')

    def test_prose_has_no_semicolons(self):
        self.assertNotIn(";", server.NOTES)
        for tool in server.TOOLS:
            self.assertNotIn(";", tool["description"])
        js = (SITE / "app.js").read_text()
        for text in re.findall(r'"([A-Z][^"]{30,})"', js):
            self.assertNotIn(";", text)


if __name__ == "__main__":
    unittest.main()
