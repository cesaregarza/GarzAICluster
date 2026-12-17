"""Tests for helm/mcallen/site/server.py. Run with
python3 -m unittest discover -s helm/mcallen/tests
They use a small fixture, not the published data.json.
"""

import http.client
import importlib.util
import json
import pathlib
import re
import shutil
import socket
import tempfile
import threading
import unittest

SITE = pathlib.Path(__file__).resolve().parent.parent / "site"
spec = importlib.util.spec_from_file_location("valley_server", SITE / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)

ORIGIN = "https://mcallen.garz.ai"


def place(rid, name, city, activity, price, menu=(), service="2026-12-01", **extra):
    record = {
        "id": rid,
        "name": name,
        "street": "100 Main St",
        "city": city,
        "cuisine": extra.pop("cuisine", "Mexican"),
        "checked": "2026-12-10",
        "activity": activity,
        "serviceDate": service,
        "description": "",
        "food": extra.pop("food", ""),
        "hours": "",
        "price": price,
        "priceBasis": "restaurant" if price is not None else "none",
        "menu": [{"dish": d, "price": p} for d, p in menu],
        "sources": [
            {"label": "Site", "url": "https://example.com/" + rid},
            {"label": "Bad", "url": "javascript:alert(1)"},
        ],
    }
    record.update(extra)
    return record


FIXTURE = {
    "updated": "2026-12-17",
    "research": {"visits": 3, "posts": 5},
    "restaurants": [
        place("taco-uno", "Taquería Uno", "McAllen", "recent", 9, [("Tacos de trompo", 2.5)]),
        place("pho-mission", "Pho Mission", "Mission", "recent", 14, [("Pho tai", 13)], cuisine="Vietnamese"),
        place("old-diner", "Old Diner", "McAllen", "unknown", None, service=None),
        place("bbq-pharr", "Pharr BBQ", "Pharr", "indirect", 18, food="Brisket by the pound"),
    ]
    + [place("filler-%02d" % i, "Cafe %02d" % i, "Edinburg", "indirect", 11) for i in range(20)],
}
FIXTURE_BYTES = (json.dumps(FIXTURE, ensure_ascii=False, indent=1) + "\n").encode()


class ServerTest(unittest.TestCase):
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

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp, data

    def rpc(self, payload, headers=None):
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        h.update(headers or {})
        resp, data = self.request("POST", "/mcp", json.dumps(payload), h)
        return resp, (json.loads(data) if data else None)

    def call(self, name, arguments, rid=1):
        resp, reply = self.rpc({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                "params": {"name": name, "arguments": arguments}})
        self.assertEqual(resp.status, 200)
        return reply["result"]

    # -- HTTP ---------------------------------------------------------------

    def test_healthz(self):
        resp, data = self.request("GET", "/healthz")
        self.assertEqual((resp.status, data), (200, b"ok\n"))

    def test_api_returns_exact_file(self):
        resp, data = self.request("GET", "/api/restaurants")
        self.assertEqual(resp.status, 200)
        self.assertEqual(data, FIXTURE_BYTES)
        self.assertTrue(resp.getheader("Content-Type").startswith("application/json"))

    def test_gzip_and_etag(self):
        resp, data = self.request("GET", "/api/restaurants", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(resp.getheader("Content-Encoding"), "gzip")
        etag = resp.getheader("ETag")
        resp, data = self.request("GET", "/api/restaurants", headers={"If-None-Match": etag})
        self.assertEqual((resp.status, data), (304, b""))

    def test_index_headers(self):
        resp, data = self.request("GET", "/")
        self.assertEqual(resp.status, 200)
        csp = resp.getheader("Content-Security-Policy")
        self.assertIn("default-src 'none'", csp)
        self.assertIn("script-src 'self'", csp)
        self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
        self.assertNotIn("Python", resp.getheader("Server"))

    def test_place_deep_link(self):
        resp, data = self.request("GET", "/place/taco-uno")
        self.assertEqual(resp.status, 200)
        self.assertIn(b"Valley Table", data)
        resp, _ = self.request("GET", "/place/nope")
        self.assertEqual(resp.status, 404)

    def test_unknown_paths_404(self):
        for path in ("/data.json", "/server.py", "/../server.py", "/site/index.html"):
            resp, _ = self.request("GET", path)
            self.assertEqual(resp.status, 404, path)

    def test_mcp_get_and_delete_405(self):
        for method in ("GET", "DELETE"):
            resp, _ = self.request(method, "/mcp")
            self.assertEqual(resp.status, 405)
            self.assertEqual(resp.getheader("Allow"), "POST")

    # -- MCP transport -------------------------------------------------------

    def test_initialize_negotiates_versions(self):
        for version in ("2025-03-26", "2025-06-18", "2025-11-25"):
            resp, reply = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                    "params": {"protocolVersion": version, "capabilities": {},
                                               "clientInfo": {"name": "t", "version": "0"}}})
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.getheader("Content-Type"), "application/json")
            self.assertIsNone(resp.getheader("Mcp-Session-Id"))
            self.assertEqual(reply["result"]["protocolVersion"], version)
            self.assertIn("tools", reply["result"]["capabilities"])
        _, reply = self.rpc({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                             "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(reply["result"]["protocolVersion"], "2025-11-25")

    def test_notification_202(self):
        resp, reply = self.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(resp.status, 202)
        self.assertIsNone(reply)

    def test_ping_and_unknown_method(self):
        _, reply = self.rpc({"jsonrpc": "2.0", "id": "a", "method": "ping"})
        self.assertEqual(reply, {"jsonrpc": "2.0", "id": "a", "result": {}})
        _, reply = self.rpc({"jsonrpc": "2.0", "id": 3, "method": "resources/list"})
        self.assertEqual(reply["error"]["code"], -32601)

    def test_bad_requests(self):
        resp, data = self.request("POST", "/mcp", "{", {"Content-Type": "application/json"})
        self.assertEqual((resp.status, json.loads(data)["error"]["code"]), (400, -32700))
        resp, reply = self.rpc([{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        self.assertEqual((resp.status, reply["error"]["code"]), (400, -32600))
        resp, _ = self.request("POST", "/mcp", "{}", {"Content-Type": "text/plain"})
        self.assertEqual(resp.status, 415)
        # Announce an oversized body without sending it, so the reply is not raced by a reset.
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                         b"Content-Length: %d\r\n\r\n" % (server.MAX_BODY + 1))
            self.assertTrue(sock.recv(64).startswith(b"HTTP/1.0 413"))
        resp, _ = self.request("POST", "/mcp", "[" * 60000, {"Content-Type": "application/json"})
        self.assertEqual(resp.status, 400)

    def test_origin_and_version_header(self):
        resp, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Origin": "https://evil.example"})
        self.assertEqual(resp.status, 403)
        resp, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"Origin": ORIGIN})
        self.assertEqual(resp.status, 200)
        resp, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"MCP-Protocol-Version": "2020-01-01"})
        self.assertEqual(resp.status, 400)
        resp, _ = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"MCP-Protocol-Version": "2025-06-18"})
        self.assertEqual(resp.status, 200)

    # -- tools ---------------------------------------------------------------

    def test_tools_list_read_only(self):
        _, reply = self.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {t["name"]: t for t in reply["result"]["tools"]}
        self.assertEqual(set(tools), {"search_restaurants", "get_restaurant"})
        for tool in tools.values():
            self.assertTrue(tool["annotations"]["readOnlyHint"])

    def test_search_default_order_and_dishes(self):
        result = self.call("search_restaurants", {})
        data = result["structuredContent"]
        self.assertFalse(result["isError"])
        self.assertEqual(data["results"][0]["id"], "taco-uno")
        self.assertEqual(data["total"], 24)
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        data = self.call("search_restaurants", {"query": "trompo"})["structuredContent"]
        self.assertEqual([r["id"] for r in data["results"]], ["taco-uno"])
        data = self.call("search_restaurants", {"query": "taqueria"})["structuredContent"]
        self.assertEqual(data["total"], 1)

    def test_search_filters(self):
        data = self.call("search_restaurants", {"city": "mission"})["structuredContent"]
        self.assertEqual([r["id"] for r in data["results"]], ["pho-mission"])
        data = self.call("search_restaurants", {"max_price": 10})["structuredContent"]
        self.assertEqual([r["id"] for r in data["results"]], ["taco-uno"])
        data = self.call("search_restaurants", {"recent_only": True})["structuredContent"]
        self.assertEqual({r["id"] for r in data["results"]}, {"taco-uno", "pho-mission"})
        data = self.call("search_restaurants", {"city": "Laredo"})["structuredContent"]
        self.assertIn("McAllen", data["known_cities"])

    def test_search_limit_cap_and_offset(self):
        data = self.call("search_restaurants", {"limit": 50})["structuredContent"]
        self.assertEqual((len(data["results"]), data["limit"], data["next_offset"]), (15, 15, 15))
        data = self.call("search_restaurants", {"limit": 15, "offset": 15})["structuredContent"]
        self.assertEqual((len(data["results"]), data["next_offset"]), (9, None))

    def test_sources_https_only(self):
        data = self.call("get_restaurant", {"id": "taco-uno"})["structuredContent"]
        self.assertEqual([s["url"] for s in data["restaurant"]["sources"]], ["https://example.com/taco-uno"])
        self.assertEqual(data["page"], ORIGIN + "/place/taco-uno")

    def test_tool_errors(self):
        self.assertTrue(self.call("get_restaurant", {"id": "missing"})["isError"])
        self.assertTrue(self.call("search_restaurants", {"limit": "ten"})["isError"])
        self.assertTrue(self.call("search_restaurants", {"max_price": True})["isError"])
        _, reply = self.rpc({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                             "params": {"name": "delete_everything", "arguments": {}}})
        self.assertEqual(reply["error"]["code"], -32602)
        _, reply = self.rpc({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                             "params": {"name": ["search_restaurants"], "arguments": {}}})
        self.assertEqual(reply["error"]["code"], -32602)

    def test_unknown_arguments_rejected(self):
        result = self.call("search_restaurants", {"maxPrice": 1})
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        self.assertIn("maxPrice", text)
        self.assertIn("Did you mean max_price?", text)
        self.assertNotIn("structuredContent", result)
        result = self.call("get_restaurant", {"id": "taco-uno", "verbose": True})
        self.assertTrue(result["isError"])
        self.assertIn("verbose", result["content"][0]["text"])
        result = self.call("search_restaurants", {"x" * 500: 1})
        self.assertTrue(result["isError"])
        self.assertLess(len(result["content"][0]["text"]), 300)
        # Every documented argument is still accepted.
        result = self.call("search_restaurants", {"query": "", "city": "McAllen", "max_price": 30,
                                                  "recent_only": False, "limit": 5, "offset": 0})
        self.assertFalse(result["isError"])

    def test_notes_explain_fields(self):
        for phrase in ("local means", "serviceDate", "null", "per person"):
            self.assertIn(phrase, server.NOTES)

    def test_odd_ids_still_answered(self):
        body = '{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}'
        resp, data = self.request("POST", "/mcp", body, {"Content-Type": "application/json"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(json.loads(data)["result"], {})


class FrontendTest(unittest.TestCase):
    def test_no_unsafe_dom_or_offsite_assets(self):
        js = (SITE / "app.js").read_text()
        html = (SITE / "index.html").read_text()
        self.assertNotRegex(js, r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(")
        self.assertNotRegex(html, r"<script(?![^>]*src=\"/app\.js\")")
        self.assertNotRegex(html, r"(src|href)=\"(https?:)?//")
        self.assertNotRegex(html, r"style=\"")

    def test_prose_has_no_semicolons(self):
        html = (SITE / "index.html").read_text()
        text = re.sub(r"<svg.*?</svg>|<[^>]+>", " ", html, flags=re.S)
        self.assertNotIn(";", text)


if __name__ == "__main__":
    unittest.main()
