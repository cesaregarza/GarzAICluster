#!/usr/bin/env python3
"""Valley Table web service.

Serves the guide, its data file and a stateless, read-only MCP endpoint
(streamable HTTP transport, JSON replies only). Standard library only.

Every served file comes from a fixed allowlist and is read once at startup.
After that the process touches neither the filesystem nor the network.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import re
import sys
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote, urlsplit

SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST_VERSION = SUPPORTED_VERSIONS[0]
SERVER_VERSION = "1.0.0"

MAX_BODY = 64 * 1024
MAX_CONNECTIONS = 32
SOCKET_TIMEOUT = 15
MAX_LIMIT = 15
DEFAULT_LIMIT = 10
MAX_OFFSET = 100_000
MAX_TOKENS = 12

# URL path -> (file in the site directory, content type). Nothing else is read.
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/api/restaurants": ("data.json", "application/json; charset=utf-8"),
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
        "form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Strict-Transport-Security": "max-age=31536000",
}

ACTIVITY_RANK = {"recent": 0, "indirect": 1, "unknown": 2}

NOTES = (
    "Baton coordinates research agents that check restaurant sites, menus and dated "
    "reports online. The price field estimates one meal per person before tax, tips "
    "and fees. Sample prices in menu (dishes in search results) are single items kept "
    "separate from that estimate. The priceBasis field names where the estimate comes "
    "from. A basis of delivery means delivery app prices, which often run higher. A "
    "basis of local means typical prices at comparable places nearby. An activity of "
    "recent means dated evidence of service, including drinks, takeaway or delivery, "
    "in the 90 days before checked. An activity of indirect means menus, listings or "
    "dated reports that suggest operation without showing service in that window. An "
    "activity of unknown means no recent evidence either way. The serviceDate field is "
    "the date on the report or page, which can be its publication date, and is null "
    "when no exact day is known, for example month-only evidence. Hours come from "
    "sources and may be out of date. The guide makes no claim about in-person visits, "
    "being open now or a particular kitchen service."
)

TOOLS = [
    {
        "name": "search_restaurants",
        "title": "Search restaurants",
        "description": (
            "Search the Valley Table guide to restaurants in McAllen and the Texas "
            "Rio Grande Valley. Words match names, dishes, cuisines, streets, cities "
            "and descriptions. Results are ordered with recent dated evidence of service "
            "and sample menu prices first, and each result links to its sources."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "Words to match, for example 'tacos de trompo' or 'pho'.",
                },
                "city": {
                    "type": "string",
                    "maxLength": 80,
                    "description": "Exact city name, for example McAllen, Edinburg, Mission or Pharr.",
                },
                "max_price": {
                    "type": "number",
                    "minimum": 0,
                    "description": "Highest per-person meal estimate in US dollars. Places without an estimate are excluded.",
                },
                "recent_only": {
                    "type": "boolean",
                    "description": "Only places with dated evidence of service in the 90 days before their check.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": MAX_LIMIT,
                    "default": DEFAULT_LIMIT,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Search restaurants",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    {
        "name": "get_restaurant",
        "title": "Get restaurant",
        "description": (
            "Get one Valley Table entry by id, with address, hours as listed, meal "
            "estimate and basis, sample menu prices, evidence date and source links."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "maxLength": 200, "description": "Restaurant id from search_restaurants."}
            },
            "required": ["id"],
            "additionalProperties": False,
        },
        "annotations": {
            "title": "Get restaurant",
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
]

INSTRUCTIONS = (
    "Read-only guide to restaurants in McAllen and the Rio Grande Valley of Texas, "
    "powered by Baton. Use search_restaurants to find places and get_restaurant for "
    "full details. Cite the source links. " + NOTES
)


def fold(value: object) -> str:
    """Lowercase and strip accents so 'Jalapeño' matches 'jalapeno'."""
    text = unicodedata.normalize("NFKD", str(value or "").lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def https_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 2048:
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.netloc)


class ToolError(Exception):
    """Invalid tool input, reported to the client as isError."""


class Asset:
    def __init__(self, body: bytes, content_type: str):
        self.body = body
        self.gzipped = gzip.compress(body, mtime=0)
        self.content_type = content_type
        self.etag = '"%s"' % hashlib.sha256(body).hexdigest()[:32]


class Guide:
    """Loaded data plus the read-only search used by MCP."""

    def __init__(self, data: dict, public_url: str):
        restaurants = data.get("restaurants") if isinstance(data, dict) else None
        if not isinstance(restaurants, list):
            raise ValueError("data.json needs a restaurants list")
        self.public_url = public_url.rstrip("/")
        self.by_id: dict[str, dict] = {}
        for r in restaurants:
            rid = r.get("id") if isinstance(r, dict) else None
            if not isinstance(rid, str) or not rid or rid in self.by_id:
                raise ValueError("every restaurant needs a unique non-empty string id")
            self.by_id[rid] = r

        ordered = sorted(restaurants, key=lambda r: fold(r.get("name")))
        ordered.sort(key=lambda r: str(r.get("serviceDate") or ""), reverse=True)
        ordered.sort(
            key=lambda r: (
                ACTIVITY_RANK.get(r.get("activity"), 3),
                0 if r.get("menu") else 1,
                0 if fold(r.get("city")) == "mcallen" else 1,
            )
        )
        self.ordered = ordered
        self.haystack = {r["id"]: self._haystack(r) for r in ordered}
        self.cities = sorted({str(r.get("city") or "") for r in ordered} - {""})

    @staticmethod
    def _haystack(r: dict) -> str:
        parts = [r.get(k) for k in ("name", "street", "city", "cuisine", "description", "food")]
        for item in r.get("menu") or []:
            if isinstance(item, dict):
                parts.append(item.get("dish"))
        return fold(" ".join(str(p) for p in parts if p))

    def page_url(self, rid: str) -> str:
        return "%s/place/%s" % (self.public_url, quote(rid, safe=""))

    @staticmethod
    def sources(r: dict, limit: int | None = None) -> list[dict]:
        out = [
            {"label": str(s.get("label") or ""), "url": s["url"]}
            for s in r.get("sources") or []
            if isinstance(s, dict) and https_url(s.get("url"))
        ]
        return out[:limit] if limit else out

    def summary(self, r: dict) -> dict:
        menu = [m for m in r.get("menu") or [] if isinstance(m, dict)]
        food = str(r.get("food") or "")
        return {
            "id": r["id"],
            "name": r.get("name"),
            "street": r.get("street"),
            "city": r.get("city"),
            "cuisine": r.get("cuisine"),
            "price": r.get("price"),
            "priceBasis": r.get("priceBasis"),
            "activity": r.get("activity"),
            "serviceDate": r.get("serviceDate"),
            "checked": r.get("checked"),
            "food": food if len(food) <= 240 else food[:237].rstrip() + "...",
            "dishes": [{"dish": m.get("dish"), "price": m.get("price")} for m in menu[:3]],
            "page": self.page_url(r["id"]),
            "sources": self.sources(r, 3),
        }

    def search(self, args: dict) -> dict:
        query = _str_arg(args, "query", 200)
        city = _str_arg(args, "city", 80)
        recent_only = args.get("recent_only", False)
        if not isinstance(recent_only, bool):
            raise ToolError("recent_only must be true or false")
        max_price = args.get("max_price")
        if max_price is not None and (
            isinstance(max_price, bool)
            or not isinstance(max_price, (int, float))
            or not math.isfinite(max_price)
            or max_price < 0
        ):
            raise ToolError("max_price must be a non-negative number")
        limit = min(_int_arg(args, "limit", DEFAULT_LIMIT, 1), MAX_LIMIT)
        offset = _int_arg(args, "offset", 0, 0)
        if offset > MAX_OFFSET:
            raise ToolError("offset is too large")

        tokens = re.findall(r"\w+", fold(query))[:MAX_TOKENS]
        city_key = fold(city)
        matches = []
        for r in self.ordered:
            if city_key and fold(r.get("city")) != city_key:
                continue
            if recent_only and r.get("activity") != "recent":
                continue
            if max_price is not None:
                price = r.get("price")
                if isinstance(price, bool) or not isinstance(price, (int, float)) or price > max_price:
                    continue
            hay = self.haystack[r["id"]]
            if all(t in hay for t in tokens):
                matches.append(r)

        page = matches[offset : offset + limit]
        result = {
            "total": len(matches),
            "offset": offset,
            "limit": limit,
            "next_offset": offset + limit if offset + limit < len(matches) else None,
            "results": [self.summary(r) for r in page],
            "notes": NOTES,
        }
        if city_key and city_key not in {fold(c) for c in self.cities}:
            result["known_cities"] = self.cities
        return result

    def get(self, args: dict) -> dict:
        rid = args.get("id")
        if not isinstance(rid, str) or not rid or len(rid) > 200:
            raise ToolError("id must be a non-empty string")
        r = self.by_id.get(rid)
        if r is None:
            raise ToolError("No restaurant has id %r. Use search_restaurants to find ids." % rid)
        record = dict(r)
        record["sources"] = self.sources(r)
        return {"restaurant": record, "page": self.page_url(rid), "notes": NOTES}


def _str_arg(args: dict, key: str, max_len: int) -> str:
    value = args.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_len:
        raise ToolError("%s must be a string of at most %d characters" % (key, max_len))
    return value.strip()


def _int_arg(args: dict, key: str, default: int, minimum: int) -> int:
    value = args.get(key, default)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ToolError("%s must be an integer of at least %d" % (key, minimum))
    return value


def rpc_error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def tool_result(payload: dict, is_error: bool = False) -> dict:
    text = payload["error"] if is_error else json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    result = {"content": [{"type": "text", "text": text}], "isError": is_error}
    if not is_error:
        result["structuredContent"] = payload
    return result


def check_arg_names(tool: str, args: dict, allowed: tuple) -> None:
    """Reject keys the schema does not list, so a typo such as maxPrice is never silently ignored."""
    unknown = [k for k in args if k not in allowed]
    if not unknown:
        return
    key = str(unknown[0])
    shown = key if len(key) <= 40 else key[:40] + "..."
    def squash(s: str) -> str:
        return re.sub(r"[^a-z0-9]", "", s.lower())

    hint = next((" Did you mean %s?" % a for a in allowed if squash(a) == squash(key)), "")
    raise ToolError(
        "Unknown argument %r.%s %s accepts %s."
        % (shown, hint, tool, ", ".join(allowed) if allowed else "no arguments")
    )


class MCP:
    def __init__(self, guide: Guide):
        self.tools = {"search_restaurants": guide.search, "get_restaurant": guide.get}
        self.arg_names = {t["name"]: tuple(t["inputSchema"]["properties"]) for t in TOOLS}

    def handle(self, msg) -> tuple[int, dict | None]:
        """Return (HTTP status, JSON-RPC reply or None for 202)."""
        if isinstance(msg, list):
            return 400, rpc_error(None, -32600, "Batch requests are not supported")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return 400, rpc_error(None, -32600, "Invalid Request")
        method = msg.get("method")
        if method is None and ("result" in msg or "error" in msg):
            return 202, None  # a client response, nothing to answer
        if "id" not in msg:
            if isinstance(method, str):
                return 202, None  # notification
            return 400, rpc_error(None, -32600, "Invalid Request")
        rid = msg["id"]
        if isinstance(rid, bool) or not isinstance(rid, (str, int)) or not isinstance(method, str):
            return 400, rpc_error(None, -32600, "Invalid Request")
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return 200, rpc_error(rid, -32602, "params must be an object")

        if method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": requested if requested in SUPPORTED_VERSIONS else LATEST_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "valley-table", "title": "Valley Table", "version": SERVER_VERSION},
                "instructions": INSTRUCTIONS,
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            fn = self.tools.get(name) if isinstance(name, str) else None
            if fn is None:
                return 200, rpc_error(rid, -32602, "Unknown tool")
            args = params.get("arguments")
            if args is None:
                args = {}
            try:
                if not isinstance(args, dict):
                    raise ToolError("arguments must be an object")
                check_arg_names(name, args, self.arg_names[name])
                result = tool_result(fn(args))
            except ToolError as exc:
                result = tool_result({"error": str(exc)}, is_error=True)
        else:
            return 200, rpc_error(rid, -32601, "Method not found")
        return 200, {"jsonrpc": "2.0", "id": rid, "result": result}


class App:
    def __init__(self, root: str, public_url: str, origins: list[str]):
        self.assets = {}
        for path, (name, ctype) in ASSETS.items():
            with open(os.path.join(root, name), "rb") as fh:
                self.assets[path] = Asset(fh.read(), ctype)
        data = json.loads(self.assets["/api/restaurants"].body)
        self.guide = Guide(data, public_url)
        self.mcp = MCP(self.guide)
        self.origins = frozenset(o.rstrip("/") for o in origins if o)


class Handler(BaseHTTPRequestHandler):
    server_version = "ValleyTable"
    sys_version = ""
    timeout = SOCKET_TIMEOUT
    app: App  # set by make_server

    # -- plumbing -----------------------------------------------------------

    def version_string(self):
        return self.server_version

    def log_request(self, code="-", size="-"):
        path = (getattr(self, "path", "") or "").split("?", 1)[0][:200]
        method = getattr(self, "command", "") or "-"
        sys.stderr.write("%s %s %s %s\n" % (self.log_date_time_string(), method, path, code))

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), fmt % args))

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.send(code, ("%s\n" % (message or "Error")).encode(), "text/plain; charset=utf-8")

    def send(self, status, body=b"", content_type=None, headers=None):
        self.send_response(status)
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if content_type:
            self.send_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if status != 304:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and getattr(self, "command", None) != "HEAD" and status != 304:
            self.wfile.write(body)

    def send_json(self, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode()
        self.send(status, body, "application/json", {"Cache-Control": "no-store"})

    def send_asset(self, asset: Asset, status: int = 200):
        headers = {"Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if status == 200:
            headers["ETag"] = asset.etag
            tags = [t.strip() for t in self.headers.get("If-None-Match", "").split(",")]
            if asset.etag in tags or "*" in tags:
                return self.send(304, headers=headers)
        body = asset.body
        if self._accepts_gzip():
            body = asset.gzipped
            headers["Content-Encoding"] = "gzip"
        self.send(status, body, asset.content_type, headers)

    def _accepts_gzip(self) -> bool:
        for part in self.headers.get("Accept-Encoding", "").split(","):
            name, _, params = part.strip().partition(";")
            if name.strip().lower() == "gzip":
                return params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
        return False

    def _path(self) -> str:
        return (getattr(self, "path", "") or "").split("?", 1)[0].split("#", 1)[0]

    # -- methods ------------------------------------------------------------

    def do_GET(self):
        path = self._path()
        if path == "/healthz":
            return self.send(200, b"ok\n", "text/plain; charset=utf-8", {"Cache-Control": "no-store"})
        if path == "/mcp":
            return self.send(405, b"Use POST\n", "text/plain; charset=utf-8", {"Allow": "POST"})
        if path.startswith("/place/"):
            rid = unquote(path[len("/place/") :])
            status = 200 if rid in self.app.guide.by_id else 404
            return self.send_asset(self.app.assets["/"], status)
        asset = self.app.assets.get(path)
        if asset is None:
            return self.send(404, b"Not found\n", "text/plain; charset=utf-8")
        return self.send_asset(asset)

    do_HEAD = do_GET

    def do_POST(self):
        if self._path() != "/mcp":
            return self.send(404, b"Not found\n", "text/plain; charset=utf-8")
        # Size checks come first. A bounded body is then read in full so a rejection
        # below never leaves unread bytes that would reset the connection.
        length = self.headers.get("Content-Length")
        if length is None or self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return self.send_json(411, rpc_error(None, -32600, "Content-Length required"))
        try:
            size = int(length)
        except ValueError:
            size = -1
        if size < 0:
            self.close_connection = True
            return self.send_json(400, rpc_error(None, -32600, "Invalid Content-Length"))
        if size > MAX_BODY:
            self.close_connection = True
            return self.send_json(413, rpc_error(None, -32600, "Request body too large"))
        raw = self.rfile.read(size)
        origin = self.headers.get("Origin")
        if origin is not None and origin.rstrip("/") not in self.app.origins:
            return self.send_json(403, rpc_error(None, -32600, "Origin not allowed"))
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version not in SUPPORTED_VERSIONS:
            return self.send_json(400, rpc_error(None, -32600, "Unsupported MCP-Protocol-Version"))
        ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            return self.send_json(415, rpc_error(None, -32600, "Content-Type must be application/json"))
        try:
            msg = json.loads(raw)
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self.send_json(400, rpc_error(None, -32700, "Parse error"))
        try:
            status, reply = self.app.mcp.handle(msg)
            body = None if reply is None else json.dumps(reply, separators=(",", ":")).encode()
        except Exception as exc:  # never hang up silently
            self.log_message("mcp error %s", type(exc).__name__)
            return self.send_json(500, rpc_error(None, -32603, "Internal error"))
        if body is None:
            return self.send(202)
        return self.send(status, body, "application/json", {"Cache-Control": "no-store"})

    def _not_allowed(self):
        allow = "POST" if self._path() == "/mcp" else "GET, HEAD"
        self.send(405, b"Method not allowed\n", "text/plain; charset=utf-8", {"Allow": allow})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, max_connections=MAX_CONNECTIONS):
        super().__init__(address, handler)
        self._slots = threading.BoundedSemaphore(max_connections)

    def process_request(self, request, client_address):
        self._slots.acquire()
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def make_server(root: str, host: str, port: int, public_url: str, origins: list[str]) -> Server:
    app = App(root, public_url, origins)
    handler = type("BoundHandler", (Handler,), {"app": app})
    return Server((host, port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=os.path.dirname(os.path.abspath(__file__)))
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    public_url = os.environ.get("PUBLIC_URL", "https://mcallen.garz.ai")
    origins = os.environ.get("ALLOWED_ORIGINS", public_url).split(",")
    server = make_server(args.root, args.host, args.port, public_url, [o.strip() for o in origins])
    sys.stderr.write("Valley Table listening on %s:%d\n" % (args.host, args.port))
    server.serve_forever()


if __name__ == "__main__":
    main()
