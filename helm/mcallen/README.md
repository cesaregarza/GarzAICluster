# mcallen (Valley Table)

Valley Table is a restaurant guide to McAllen and the Texas Rio Grande Valley,
served at https://mcallen.garz.ai. It runs as one stdlib Python process
(`site/server.py`) with a read-only MCP endpoint at `POST /mcp`.

## Ownership

App code, data, tests and the research importer live in
`cesaregarza/valley-table` and are edited only there. This chart owns the
deployment and holds a generated copy of the runtime files from one immutable
app commit, named in `SOURCE`. Do not edit anything under `site/` or
`licenses/` by hand. Promote a new app commit instead.

| Path | What |
| --- | --- |
| `site/` | runtime files copied byte for byte from the app commit |
| `licenses/` | Geist font licenses kept for redistribution, not shipped to the pod |
| `SOURCE` | the full app commit SHA on one line |
| `promote.py` | stdlib helper that copies and verifies the files |

Nothing deploys from the app repository. A change reaches the cluster only as a
reviewed commit to this repository that Argo CD then syncs.

## Promote an app commit

```sh
python3 helm/mcallen/promote.py /absolute/path/to/valley-table <40-char-sha>
```

The helper reads each allowlisted path as a Git blob at that commit, so the
app worktree state does not matter. It rejects a short or uppercase SHA, a SHA
that is not a commit, missing or empty files, symlinks, submodules and
directories, and any blob whose content does not match its object id. All
checks pass before anything is written, and `SOURCE` is written last. It never
deletes files, fetches, or touches Git refs, and it warns about files in
`site/` or `licenses/` outside the allowlist.

Allowlist

- `site/` app.js, base.css, catalog.py, data.json, favicon.svg,
  geist-mono.woff2, geist.woff2, hours.py, index.html, place.css, place.py,
  server.py, style.css
- `licenses/` LICENSE-geist-mono.txt, LICENSE-geist.txt

Review the resulting diff and commit it with `SOURCE` in the same commit.

## Verify

```sh
python3 helm/mcallen/promote.py --check /absolute/path/to/valley-table "$(cat helm/mcallen/SOURCE)"
helm template mcallen helm/mcallen >/dev/null
```

`--check` writes nothing. It exits 1 if `SOURCE` names a different commit, if
any allowlisted file is missing or differs from the blob at that commit, or if
an unexpected file sits in `site/` or `licenses/`. Rendering fails if `SOURCE`
is not exactly one 40 character lowercase SHA and a newline, if any runtime
file is missing or empty, or if either ConfigMap would pass roughly 1000000
encoded bytes.

On the cluster, the pod template carries the annotation
`valley-table.garz.ai/source-revision` with the promoted SHA.

```sh
kubectl -n garz-ai get deploy mcallen \
  -o jsonpath='{.spec.template.metadata.annotations.valley-table\.garz\.ai/source-revision}'
```

## Rollback

Promote the earlier app commit with the helper, or revert the promotion commit
in this repository. Either way `SOURCE` and `site/` move together, and the
checksum annotation rolls the pod on sync.

## Deploy

Argo CD application `argocd/applications/mcallen.yaml` syncs this chart into
`garz-ai`, with the same ingress class, external-dns and cert-manager pattern
as `health-buddy-site`. The pod runs the official `python:3.13-slim` image as
UID/GID 65532 with a read-only root filesystem, no capabilities, RuntimeDefault
seccomp and no service account token. It downloads nothing at start.

The runtime files ship as ConfigMap `binaryData` from an explicit name list in
`templates/configmap.yaml` (`<release>-app` and `<release>-data`, mounted
together at `/app`), so file contents never pass through `tpl`. Licenses, the
helper, tests and this README never reach the pod. The pod template carries a
checksum of both ConfigMaps, so any promoted change rolls the pod.

Both ConfigMaps are annotated `argocd.argoproj.io/sync-options: ServerSideApply=true`
because client-side apply would copy a several-hundred-KB `data.json` into the
`last-applied-configuration` annotation, which is capped at 256 KiB.

## Run locally

Tests and local development live in the app repository. To serve the pinned
copy from here

```sh
python3 helm/mcallen/site/server.py --root helm/mcallen/site --port 8080
```

For a local browser against `/mcp`, add the local origin with
`ALLOWED_ORIGINS=https://mcallen.garz.ai,http://localhost:8080`.
