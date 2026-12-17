# mcallen (Valley Table)

Valley Table is a restaurant guide to McAllen and the Texas Rio Grande Valley,
served at https://mcallen.garz.ai. It is powered by Baton research. One stdlib
Python process (`site/server.py`, no dependencies) serves:

| Path | What |
| --- | --- |
| `GET /` and `GET /place/<id>` | the guide (`index.html`, `app.js`, `style.css`, `favicon.svg`). Unknown ids get 404 with the same page |
| `GET /api/restaurants` | `site/data.json`, byte for byte |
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

## Test locally

```sh
python3 -m unittest discover -s helm/mcallen/tests
python3 helm/mcallen/site/server.py --port 8080   # needs site/data.json
```

For a local browser against `/mcp`, add the local origin:
`ALLOWED_ORIGINS=https://mcallen.garz.ai,http://localhost:8080`.
