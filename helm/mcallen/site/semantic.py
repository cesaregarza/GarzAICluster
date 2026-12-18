"""Semantic lookup over checked menu dishes, for the Explore dialog.

research/build_index.py embeds, offline, the exact ordered texts that
discovery.corpus() returns and writes them to menu.idx: compact signed 8-bit
vectors behind a header and checksum that bind the model, the dimensions and
those exact inputs. At runtime one visitor phrase at a time goes to the
embeddings API under fixed per-process quotas and comes back as one cosine
similarity per corpus text.

The API key is read once, at construction, from the absolute path named by
VALLEY_TABLE_OPENAI_KEY_FILE. Any key or index problem leaves the lookup
unavailable. Construction never touches the network. Errors are opaque and
never carry the key, the phrase or provider text. Standard library only.
"""

from __future__ import annotations

import array
import collections
import hashlib
import hmac
import http.client
import json
import math
import operator
import os
import re
import ssl
import struct
import threading
import time
import unicodedata

MODEL = "text-embedding-3-small"
DIM = 256
HOST = "api.openai.com"
PATH = "/v1/embeddings"
INDEX_NAME = "menu.idx"
KEY_FILE_ENV = "VALLEY_TABLE_OPENAI_KEY_FILE"

QUERY_TIMEOUT = 8.0
MAX_QUERY_CHARS = 200
MAX_INDEX_BYTES = 4_000_000
MAX_KEY_BYTES = 512
ROW_BYTES = 12_000  # generous JSON size of one row of DIM floats
CONCURRENCY = 2
PER_MINUTE = 10
PER_DAY = 300
CACHE_SIZE = 128
CACHE_TTL = 600.0

KEY_RE = re.compile(r"[A-Za-z0-9_-]{20,400}")

# Index layout, little-endian: magic, model name (NUL padded), dimensions,
# text count, distinct text count, binding digest; then one DIM-byte signed
# vector per distinct text in first-seen order; then SHA-256 of all before it.
MAGIC = b"VTMENU1\n"
HEAD = struct.Struct("<8s32sHII32s")
SEAL = 32


class Unavailable(Exception):
    """The lookup cannot answer. Carries no detail."""

    def __init__(self):
        super().__init__("semantic lookup unavailable")


class Limited(Exception):
    """A quota or the concurrency cap is reached. Carries no detail."""

    def __init__(self):
        super().__init__("semantic lookup limited")


def _now() -> float:
    return time.monotonic()


# ---- index -------------------------------------------------------------------


def unique(texts: list[str]) -> list[str]:
    """Distinct texts in first-seen order, the order vectors are stored in."""
    return list(dict.fromkeys(texts))


def binding(texts: list[str]) -> bytes:
    """Digest of the model, the dimensions and the exact ordered texts."""
    h = hashlib.sha256(b"valley-table menu index\0" + MODEL.encode() + b"\0")
    h.update(struct.pack("<HI", DIM, len(texts)))
    for text in texts:
        if not isinstance(text, str):
            raise ValueError("corpus texts must be strings")
        raw = text.encode("utf-8")
        h.update(struct.pack("<I", len(raw)) + raw)
    return h.digest()


def unit(vector) -> list[float]:
    """A finite DIM-length vector scaled to length one."""
    if not isinstance(vector, list) or len(vector) != DIM:
        raise ValueError("vector has the wrong dimensions")
    for x in vector:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            raise ValueError("vector has a non-finite value")
    norm = math.sqrt(math.fsum(x * x for x in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("vector has no direction")
    return [x / norm for x in vector]


def quantize(vector) -> bytes:
    """A unit vector as DIM signed bytes. Cosine ignores length, so each vector
    is stretched to use the full 8-bit range."""
    values = unit(list(vector))
    top = max(abs(x) for x in values)
    return array.array("b", (round(x * 127 / top) for x in values)).tobytes()


def pack(texts: list[str], vectors: list) -> bytes:
    """Index bytes for these texts, given one vector per distinct text in order."""
    texts = list(texts)
    distinct = unique(texts)
    if not distinct or len(vectors) != len(distinct):
        raise ValueError("need one vector per distinct text")
    body = HEAD.pack(MAGIC, MODEL.encode(), DIM, len(texts), len(distinct), binding(texts))
    body += b"".join(quantize(v) for v in vectors)
    return body + hashlib.sha256(body).digest()


def unpack(blob: bytes, texts: list[str]) -> list[array.array]:
    """The stored vectors, after checking the index belongs to exactly these texts."""
    texts = list(texts)
    distinct = unique(texts)
    if not distinct:
        raise ValueError("corpus is empty")
    if len(blob) != HEAD.size + len(distinct) * DIM + SEAL:
        raise ValueError("index size does not match the corpus")
    body, seal = blob[:-SEAL], blob[-SEAL:]
    if not hmac.compare_digest(hashlib.sha256(body).digest(), seal):
        raise ValueError("index checksum does not match")
    magic, model, dim, count, count_distinct, bound = HEAD.unpack_from(body)
    if magic != MAGIC or model != MODEL.encode().ljust(32, b"\0") or dim != DIM:
        raise ValueError("index format, model or dimensions do not match")
    if count != len(texts) or count_distinct != len(distinct) or bound != binding(texts):
        raise ValueError("index does not match the corpus")
    vectors = []
    for i in range(len(distinct)):
        start = HEAD.size + i * DIM
        vector = array.array("b", body[start : start + DIM])
        if not any(vector):
            raise ValueError("index holds an empty vector")
        vectors.append(vector)
    return vectors


def read_index(path: str) -> bytes:
    with open(path, "rb") as fh:
        blob = fh.read(MAX_INDEX_BYTES + 1)
    if len(blob) > MAX_INDEX_BYTES:
        raise ValueError("index is too large")
    return blob


# ---- provider ----------------------------------------------------------------


def valid_key(key) -> bool:
    return isinstance(key, str) and bool(KEY_RE.fullmatch(key))


def read_key() -> str | None:
    """The key from the dedicated mounted file, or None."""
    path = os.environ.get(KEY_FILE_ENV, "")
    if not path or not os.path.isabs(path):
        return None
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_KEY_BYTES + 1)
        key = raw.decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return key if len(raw) <= MAX_KEY_BYTES and valid_key(key) else None


def request_embeddings(key: str, texts: list[str], *, timeout: float) -> list[list[float]]:
    """One unit vector per text, in order, from one POST to the fixed endpoint.

    No retries, no redirects, no proxies. Raises Limited when the provider rate
    limits and Unavailable for anything else that goes wrong.
    """
    if not valid_key(key) or not texts or not all(isinstance(t, str) and t for t in texts):
        raise Unavailable()
    body = json.dumps(
        {"model": MODEL, "input": texts, "dimensions": DIM, "encoding_format": "float"},
        ensure_ascii=False,
    ).encode("utf-8")
    try:
        status, raw = _post(key, body, 4096 + ROW_BYTES * len(texts), timeout)
    except Exception:
        raise Unavailable() from None
    if status == 429:
        raise Limited()
    if status != 200:
        raise Unavailable()
    try:
        return _rows(raw, len(texts))
    except Exception:
        raise Unavailable() from None


def _post(key: str, body: bytes, cap: int, timeout: float) -> tuple[int, bytes]:
    deadline = time.monotonic() + timeout
    conn = http.client.HTTPSConnection(HOST, 443, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request("POST", PATH, body=body, headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "valley-table",
        })
        resp = conn.getresponse()
        if resp.status != 200:
            return resp.status, b""
        if (resp.getheader("Content-Encoding") or "identity").lower() != "identity":
            raise ValueError("encoded response")
        length = resp.getheader("Content-Length")
        if length is not None and (not length.isdigit() or int(length) > cap):
            raise ValueError("response too large")
        chunks, total = [], 0
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError()
            chunk = resp.read(min(65536, cap + 1 - total))
            if not chunk:
                return 200, b"".join(chunks)
            chunks.append(chunk)
            total += len(chunk)
            if total > cap:
                raise ValueError("response too large")
    finally:
        conn.close()


def _no_constant(_name):
    raise ValueError("non-finite number")


def _rows(raw: bytes, count: int) -> list[list[float]]:
    data = json.loads(raw, parse_constant=_no_constant)
    if not isinstance(data, dict) or data.get("model") != MODEL:
        raise ValueError("unexpected response")
    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("unexpected response")
    out: list = [None] * count
    for row in rows:
        index = row.get("index") if isinstance(row, dict) else None
        if type(index) is not int or not 0 <= index < count or out[index] is not None:
            raise ValueError("unexpected row index")
        out[index] = unit(row.get("embedding"))
    return out


# ---- runtime -----------------------------------------------------------------


class Gate:
    """Process-wide concurrency cap and rolling quotas on outbound calls.

    A call is counted when it is admitted, so failures use quota too. Nothing
    waits: a call over any limit is refused at once.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._minute: collections.deque = collections.deque()
        self._day: collections.deque = collections.deque()
        self._busy = 0

    def enter(self) -> None:
        with self._lock:
            now = _now()
            for stamps, span in ((self._minute, 60.0), (self._day, 86400.0)):
                while stamps and now - stamps[0] >= span:
                    stamps.popleft()
            if self._busy >= CONCURRENCY or len(self._minute) >= PER_MINUTE or len(self._day) >= PER_DAY:
                raise Limited()
            self._busy += 1
            self._minute.append(now)
            self._day.append(now)

    def leave(self) -> None:
        with self._lock:
            self._busy -= 1


_GATE = Gate()


def normalize(query) -> str:
    """NFKC, casefolded, controls dropped and spaces collapsed."""
    if not isinstance(query, str):
        return ""
    text = unicodedata.normalize("NFKC", query).casefold()
    text = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in text)
    return " ".join(text.split())


class Embeddings:
    """Cosine similarity of a phrase to every corpus text.

    available is False when the index or key is missing, malformed or does not
    match the texts; problem then names which ("index" or "key").
    """

    def __init__(self, root: str, texts: list[str]):
        self.available = False
        self.problem: str | None = None
        self._lock = threading.Lock()
        self._cache: collections.OrderedDict = collections.OrderedDict()
        try:
            texts = list(texts)
            vectors = unpack(read_index(os.path.join(root, INDEX_NAME)), texts)
        except (OSError, ValueError, TypeError):
            self.problem = "index"
            return
        key = read_key()
        if key is None:
            self.problem = "key"
            return
        position = {text: i for i, text in enumerate(unique(texts))}
        self._key = key
        self._slots = [position[text] for text in texts]
        self._vectors = vectors
        self._scales = [1 / math.sqrt(sum(x * x for x in v)) for v in vectors]
        self.available = True

    def nearest(self, query: str) -> list[float]:
        """One cosine similarity per original text, duplicates included, in order."""
        if not self.available:
            raise Unavailable()
        text = normalize(query)
        if not text or len(text) > MAX_QUERY_CHARS:
            raise Unavailable()
        tag = hashlib.sha256(text.encode("utf-8")).digest()
        vector = self._cached(tag)
        if vector is None:
            vector = self._lookup(text)
            self._store(tag, vector)
        sims = [sum(map(operator.mul, vector, v)) * s for v, s in zip(self._vectors, self._scales)]
        return [sims[i] for i in self._slots]

    def _lookup(self, text: str) -> list[float]:
        """One provider call on a daemon worker, waited on for QUERY_TIMEOUT at most.

        DNS, headers or a trickling body can stall the call itself, so the
        caller's wait is bounded here, by this one deadline. The worker keeps its
        concurrency slot until the call really ends, so stalled calls still count
        against the cap and no more than CONCURRENCY are ever live.
        """
        gate = _GATE
        gate.enter()
        done = threading.Event()
        box: list = []

        def work():
            try:
                box.append(request_embeddings(self._key, [text], timeout=QUERY_TIMEOUT)[0])
            except Limited:
                box.append(Limited)
            except Exception:
                box.append(Unavailable)
            finally:
                gate.leave()
                done.set()

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError:
            gate.leave()
            raise Unavailable() from None
        if not done.wait(QUERY_TIMEOUT):
            raise Unavailable()
        result = box[0]
        if result is Limited or result is Unavailable:
            raise result()
        return result

    def _cached(self, tag: bytes):
        with self._lock:
            hit = self._cache.get(tag)
            if hit is None:
                return None
            if hit[0] <= _now():
                del self._cache[tag]
                return None
            return hit[1]

    def _store(self, tag: bytes, vector: list[float]) -> None:
        with self._lock:
            self._cache[tag] = (_now() + CACHE_TTL, vector)
            self._cache.move_to_end(tag)
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
