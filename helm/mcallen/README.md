# mcallen (Valley Table)

Valley Table is a restaurant guide to McAllen and the Texas Rio Grande Valley,
served at https://mcallen.garz.ai. It is powered by Baton research. One stdlib
Python process (`site/server.py`, no dependencies) serves:

| Path | What |
| --- | --- |
| `GET /` and `GET /place/<id>` | the guide (`index.html`, `app.js`, `style.css`, `favicon.svg`). Unknown ids get 404 with the same page |
| `GET /api/restaurants` | `site/data.json`, byte for byte |
| `GET /api/search?q=words` | ids matching a query in guide order, with up to three matching menu items each. The page uses it so the list and MCP share one matcher. Filters, sort and paging stay in the page |
| `GET /healthz` | `ok` |
| `POST /mcp` | stateless read-only MCP, streamable HTTP with JSON replies only. Protocol versions 2025-03-26, 2025-06-18, 2025-11-25. Tools `search_restaurants` and `get_restaurant` |
| `GET /mcp`, `DELETE /mcp` | 405 |

The server reads exactly those five files once at startup and makes no network
calls. MCP requests need `Content-Type: application/json` and a
`Content-Length` of at most 64 KiB. An `Origin` header, when present, must be in
`ALLOWED_ORIGINS`. JSON-RPC batches are rejected with -32600.

## Deploy

Argo CD application `argocd/applications/mcallen.yaml` syncs this chart into
`garz-ai`, with the same ingress class, external-dns, and cert-manager pattern
as `health-buddy-site`. The pod runs the official `python:3.13-slim` image as
UID/GID 65532 with a read-only root filesystem, no capabilities, RuntimeDefault
seccomp and no service account token.

The site files ship as ConfigMap `binaryData` (`<release>-app` and
`<release>-data`, mounted together at `/app`), so file contents never pass
through `tpl`. The pod template carries a checksum of both, so editing any file
under `site/` rolls the pod. Rendering fails if `site/data.json` or any page file
is missing.

Both ConfigMaps are annotated `argocd.argoproj.io/sync-options: ServerSideApply=true`
because client-side apply would copy a several-hundred-KB `data.json` into the
`last-applied-configuration` annotation, which is capped at 256 KiB. Confirm the
cluster's Argo CD honors the per-resource option on first sync. A single
ConfigMap is capped at 1 MiB, so `data.json` must stay under roughly 750 KB.

## Update the data

Replace `site/data.json` and merge. Keep `updated` and `research` accurate, or
drop `research` and the page leaves the counts out.

A record may also carry `menus`, a list of checked source groups.

```json
"menus": [{"source": "https://example.org/menu", "checked": "2026-12-18", "channel": "restaurant",
  "items": [{"dish": "Smoked Wings Full", "price": 12, "methods": ["smoked", "fried"]},
            {"dish": "Cheeseburger", "price": null, "methods": []}]}]
```

`channel` is restaurant, pickup, delivery or listing. `methods` lists every
cooking method the source states for the item (fried, grilled, smoked, baked,
roasted, steamed, boiled, raw) and is `[]` when unknown. It is never inferred
from the dish name. Groups without an https source are ignored, unknown channels
and dates read as null, and unknown methods are dropped. Every public item,
including search matches, carries `methods`. There is no singular `method`
field. The older `menu` samples, `price` and `priceBasis` are unchanged.

A confirmed multi-location record may carry an optional string `brand`, such
as `"brand": "Ace’s BBQ"`. Set the same exact string on every location. The page
never infers a brand from names. After filters and sort, the list shows one row
per brand, titled by the brand, with the address, price and matching menu items
of the best matching branch (a branch with matching dishes wins). A disclosure
under the row links to every matching branch with its own meal estimate.
Branches outside the active filters stay out. A lone matching branch keeps its
own name and notes how many locations the brand has. Counts name restaurants and
locations separately. Place pages list the other locations and, when this
address has no checked menu, link to a sibling's menu by its address. Dishes are
never copied between branches. `/api/restaurants`, `/api/search` and MCP stay
one record per branch.

## Search

`server.py` holds the only matcher, shared by `/api/search` and
`search_restaurants`. A small English and Spanish vocabulary (`METHOD_WORDS`,
`CONCEPTS`) splits a query into cooking methods, food words and other words.

- With methods (fried wings, alitas a la parrilla, smoked fried wings), an item
  counts only when its stated `methods` include every requested one, and every
  food word sits in the main food of that dish. The main food is the text
  before a side, add-on or second dish: a slash ("Fish / Wings Combo"), "over",
  "on", "served", "with", a comma and similar. A count such as "(6 wings)" or a
  fraction such as "1/2" stays part of the dish. Street and city words may
  narrow the place. The place name never stands in for a method.
- Without methods, words found in the name, street or city narrow the place.
  Every other word and every food word must share one dish or one phrase of the
  description, so "steak enchiladas" skips a place with only Steak Bowl and
  Enchiladas Suizas, "wings" skips "Wingbar" and "wing sauce".
- Food words match whole words with synonyms ("Wingz" and "alitas" are wings).
  A broad word finds narrower kinds (burger finds Cheeseburger, potato finds
  fries) but not the reverse.
- The whole query as a run of words in a name still finds that place, unless
  the query holds only dish words or a method.

## Test locally

```sh
python3 -m unittest discover -s helm/mcallen/tests
python3 helm/mcallen/site/server.py --port 8080   # needs site/data.json
```

For a local browser against `/mcp`, add the local origin:
`ALLOWED_ORIGINS=https://mcallen.garz.ai,http://localhost:8080`.
