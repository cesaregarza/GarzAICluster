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
fetches or touches Git refs, and it warns about files in `site/` or
`licenses/` outside the allowlist. The only file it ever deletes is a chart
copy of an optional file that the commit does not have, and never through a
symlink.

Allowlist

- `site/` app.js, base.css, catalog.py, data.json, discovery.py, favicon.svg,
  foods.py, geist-mono.woff2, geist.woff2, hours.py, index.html, list.js,
  place.css, place.py, semantic.py, server.py, style.css, vocabulary.json,
  vocabulary.py
- `licenses/` LICENSE-geist-mono.txt, LICENSE-geist.txt
- optional `site/menu.idx`, the offline-built semantic index. Copied when the
  commit has it, removed from the chart when it does not.

Review the resulting diff and commit it with `SOURCE` in the same commit.

## Verify

```sh
python3 helm/mcallen/promote.py --check /absolute/path/to/valley-table "$(cat helm/mcallen/SOURCE)"
uv run python -m unittest tests.test_mcallen_chart
helm lint helm/mcallen
helm template mcallen helm/mcallen >/dev/null
```

`--check` writes nothing. It exits 1 if `SOURCE` names a different commit, if
any allowlisted file is missing or differs from the blob at that commit, if a
`site/menu.idx` remains that the commit does not have, or if an unexpected file
sits in `site/` or `licenses/`. Rendering fails if `SOURCE` is not exactly one
40 character lowercase SHA and a newline, if any runtime file is missing or
empty, if any ConfigMap would pass roughly 1000000 encoded bytes, if
`semantic.enabled` is not a boolean, or if it is true without `site/menu.idx`.
It also fails if `hours.enabled` is not a boolean, or if it is true while
`site/server.py` does not accept `--hours-snapshot`.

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

The helper's allowlist requires files that app commits from before discovery
and semantic search do not have, so promoting one of those fails its checks.
To roll back that far, revert the whole mcallen change in this repository
(chart templates, values, `promote.py`, `site/` and `SOURCE` together) rather
than promoting the older commit.

To return to a revision from before `site/foods.py` and `site/list.js`,
revert the whole redesign release commit in this repository, so its
allowlists, `site/` and `SOURCE` move back together.

App commits from before `site/vocabulary.json` and `site/vocabulary.py`,
including `b6ccec2f1c9619ad7345d5d967d228adca11b2e1`, also fail the helper's
checks. To return to one of them, revert the whole vocabulary release commit in
this repository, so `promote.py`, the ConfigMap template, `site/` and `SOURCE`
move back together.

## Deploy

Argo CD application `argocd/applications/mcallen.yaml` syncs this chart into
`garz-ai`, with the same ingress class, external-dns and cert-manager pattern
as `health-buddy-site`. The pod runs the official `python:3.13-slim` image as
UID/GID 65532 with a read-only root filesystem, no capabilities, RuntimeDefault
seccomp and no service account token. It downloads nothing at start.

The runtime files ship as ConfigMap `binaryData` from an explicit name list in
`templates/configmap.yaml` (`<release>-app`, `<release>-data`, and
`<release>-index` only when `site/menu.idx` is present, projected read-only
together at `/app`), so file contents never pass through `tpl`. Licenses, the
helper, tests and this README never reach the pod. The pod template carries a
checksum of all of them, so any promoted change rolls the pod. The externally
maintained hours ConfigMap is not part of that checksum (see Weekly hours
snapshot).

Every ConfigMap is annotated `argocd.argoproj.io/sync-options: ServerSideApply=true`
because client-side apply would copy a several-hundred-KB `data.json` into the
`last-applied-configuration` annotation, which is capped at 256 KiB.

## Live semantic search

`semantic.enabled` in `values.yaml` is `true` by default. Off, the pod has no
key mount, no key env and needs no Secret. Explore still works with local
phrase matching and its mood presets, with no live embedding search. On, the
pod mounts only key
`api-key` of Secret `mcallen-embeddings` as a read-only file at
`/var/run/secrets/valley-table/api-key` (mode 0440, group 65532 through
`fsGroup`) and sets `VALLEY_TABLE_OPENAI_KEY_FILE` to that path. Key material
never goes in values, annotations, ConfigMaps, the image or logs.

Because it is on by default, a sync needs both of these in place first.

1. Secret `mcallen-embeddings` (key `api-key`) in `garz-ai`, provisioned
   through its own SOPS release (`secrets/garz-ai/mcallen-embeddings.enc.yaml`).
   This chart does not create or read it. Without it the new pod does not
   start, and the old one keeps serving.
2. A promoted app commit that includes `site/menu.idx`. Rendering fails while
   `semantic.enabled` is true and the index is missing.

To turn live search off, set `semantic.enabled: false`. That removes both
search key mounts and their environment variables, and the app falls back to
local phrases and presets. The Secrets can be removed afterwards in their own
release. To go back to the chart from before discovery, see Rollback.

## Jev filter for Similar dishes

The production values enable `jev.enabled` together with `semantic.enabled`.
After a live embedding search, Jev can remove unrelated suggestions from
the shortlist. Exact matches stay visible.

Before enabling the filter, sync the dedicated Valley Table TypeSafe credential
through `garz-ai-secrets` (`secrets/garz-ai/mcallen-jev.enc.yaml`). Verify that
Secret `mcallen-jev` in `garz-ai` has key `api-key`. Never use a shared key.
Only the `web` container mounts that single key read-only, mode 0440, group
65532. `VALLEY_TABLE_TYPESAFE_KEY_FILE` points to
`/var/run/secrets/valley-table-jev/api-key`. The volume is optional so a
missing Secret or absent key leaves the site and live embedding search
available. The app reads both keys at startup. Roll the web pod after a
rotation or if the Secret first becomes available after startup.

To turn off just this filter, set `jev.enabled: false`. The next sync removes
its mount and environment variable while leaving embeddings enabled. Wait for
the new pod before retiring the Secret in a separate change.

## Weekly hours snapshot

`hours.enabled` in `values.yaml` is `true` for this release. On, the server
runs with `--hours-snapshot /var/run/valley-hours/guide.snapshot`, and the pod
mounts key `guide.snapshot` of ConfigMap `<fullname>-hours` (`mcallen-hours` in
production) as a read-only directory at `/var/run/valley-hours`, mode 0444. No
other key of that object reaches the pod.

This chart never creates, templates or checksums that ConfigMap. Its contents
are published separately and change without a sync or a pod restart. The
kubelet swaps the mounted file in place, usually within a minute or two, and
the server rereads it every few seconds. The volume is optional, so the pod
starts and serves the bundled `data.json` while the object or the key is
missing. The server validates each snapshot itself and keeps the guide it is
already serving when the file is missing, damaged or not allowed.

The chart also creates ServiceAccount `<fullname>-hours-writer` with a Role and
RoleBinding of the same name. The Role allows only `get` and `update` on the
ConfigMap `<fullname>-hours` in the release namespace. The account has token
automount off, no workload runs as it, and the web pod still has no service
account token or API access. The publisher reaches it by impersonation with an
existing cluster identity, so no credential is stored.

```sh
kubectl -n garz-ai get configmap mcallen-hours \
  --as=system:serviceaccount:garz-ai:mcallen-hours-writer
```

Operating notes

1. Promote an app commit whose `server.py` accepts `--hours-snapshot` before or
   together with `hours.enabled: true`. Rendering fails otherwise.
2. The writer account cannot create the ConfigMap, because a Role cannot limit
   `create` by name. Create `mcallen-hours` once, empty, with an identity that
   may, then publish through the writer account with `update` under the
   resource version that was read, and stop on a conflict.
3. Keep the Argo CD tracking label and annotation off `mcallen-hours`, so the
   application never prunes or reverts it.
4. Keep only the public hours snapshot in that object.

To roll back the data, pause publishing and put the saved earlier snapshot back
with `update` under a checked resource version. To stop using snapshots, pause
publishing and set `hours.enabled: false` in this repository. The sync removes
the flag, the mount and the writer account, Role and RoleBinding, and rolls the
pod, which then serves only the bundled `data.json`. The ConfigMap itself is
left in place and can be deleted separately. Emptying or deleting the ConfigMap
alone does not revert a running pod, which keeps its last good guide until it
restarts. Turn `hours.enabled` off in the same commit as any promotion of an
app commit from before `--hours-snapshot`.

## Run locally

Tests and local development live in the app repository. To serve the pinned
copy from here

```sh
python3 helm/mcallen/site/server.py --root helm/mcallen/site --port 8080
```

For a local browser against `/mcp`, add the local origin with
`ALLOWED_ORIGINS=https://mcallen.garz.ai,http://localhost:8080`.
