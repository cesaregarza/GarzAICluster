# mcallen (Valley Table)

Valley Table is a restaurant guide to McAllen and the Texas Rio Grande Valley,
served at https://mcallen.garz.ai with a read-only MCP endpoint at `POST /mcp`.

## Ownership

App code, data, tests, the Dockerfile and the release script live in
`cesaregarza/valley-table` and are edited only there. This chart owns the
deployments and holds no copy of the site. The original release uses
`image.digest` and `image.sourceRevision`. The second release uses
`editions.image` and `editions.reader`. The third uses `tables.image`.

Nothing deploys from the app repository. A change reaches the cluster only as a
reviewed commit to this repository that Argo CD then syncs.

## Which deployment gets the visitors

| Deployment | What it is | `serve` | Copies |
| --- | --- | --- | --- |
| `mcallen` | The original site, with the guide in its image and the weekly hours | `mcallen` | `replicaCount` |
| `mcallen-editions` | Today's site. A reader beside it brings the guide as whole files | `editions` | `editions.replicaCount` |
| `mcallen-tables` | The site that reads the database's tables. Off until `tables.enabled` is `true` | `tables` | `tables.replicaCount` |

They run independently, each with labels and a number of copies of its own.
`serve` alone says which one the Service leads visitors to. The render fails
if `serve` has another value, and if the chosen deployment is off or has no
copies. It can't see whether the pods are ready, so check that first.

**`mcallen` is not the way back.** It is the original site and has nothing that
was published since. Don't set `serve: mcallen` to undo a switch.

## The deployment `mcallen-editions`

Only `mcallen-editions` runs the additional reader. Before syncing, provision
the dedicated `mcallen-editions` Secret in the release namespace outside this
repository. Only the reader mounts its two keys, with no service account
token. Check both private image digests against the release artifacts before
updating the pins.

The reader writes a separate 32 MiB in-memory projection for each pod. The
web container mounts it read-only and has a 16 MiB temporary filesystem.
Both run without capabilities and keep read-only roots. On linux/amd64 the
web process requires Landlock ABI 4 or later and checks its outbound TCP
restriction before executing the server. Only DNS and HTTPS TCP ports are
allowed. The existing provider mounts stay available to the web process.
Keep the Ingress allowlist in sync with public assets and routes.

Before visitors reach it, confirm with direct checks that its pods have
adopted the verified guide. Check internal `/readyz`, the public response
bytes, search results and reader freshness independently. A successful
`/healthz` alone also occurs on a bundled fallback. The reader liveness
check monitors the process so a temporary upstream outage can leave the
last successful projection serving.

## Moving to the database's tables

`mcallen-tables` has the same keys and protection as `mcallen-editions`, and
more CPU and memory, because its menus grow. It has no reader, no projection and
no weekly hours, because its web container reads the database itself. For that,
this container alone may also open connections to the database's port.

### Before the first step

1. **The images.** `tables.image.digest` and `tables.image.sourceRevision` come
   from the app's release script, as for the other two. The same release has the
   old site's program too, and a reader is built from the same commit. Have both
   ready: the way back needs them (step 3).
2. **The Secret** `tables.database.secretName` in `garz-ai`. It comes from this
   repository's encrypted file `secrets/garz-ai/mcallen-tables.enc.yaml`, which
   has to be merged and synced first. It has two keys:
   `tables.database.connection` with the connection string, and
   `tables.database.certificate` with the certificate of the authority that
   signed the database's. The login may only read. The
   string must say `sslmode=verify-full` and
   `sslrootcert=<tables.database.directory>/<tables.database.certificate>`. The
   site has no other setting for this. Without them it also talks to a server
   that only pretends to be the database.
3. **The port.** `tables.database.port` is the one in the connection string. If
   they differ, the pods run but never become ready, and `/readyz` says
   `tables-unreadable`. The limit is on ports, not on hosts.
4. **The approved suggestions,** if there are any. The rules file and the places
   file each have an immutable Secret named
   `mcallen-conventions-<first 16 digits of its SHA-256>`, one with the key
   `rules.json` and one with `places.json`. Set `tables.conventionsSha256` and
   `tables.conventionsPlacesSha256` to the full digests. With both empty, the
   site runs without suggestions. One alone fails the render.
5. **The monitoring** in `helm/garz-observability` knows the new deployment. It is
   synced by hand, so look at what is running. Otherwise an alert says that
   the site is down as soon as the old copies stop.
6. **The database** has room for one more connection for each copy.

### The three steps

Each step is a change of `values.yaml`, and each takes effect when it is
merged. `research/table-switch.md` in the app repository says when, and how to
fill the tables and measure the new pods between steps 1 and 2.

| Step | Change | What it does | The way back |
| --- | --- | --- | --- |
| 1. The new deployment beside the old one | `tables.enabled: true`, with the values above | Adds `mcallen-tables`. No visitor reaches it. Its pods answer `/healthz`, but `/readyz` only once the tables are filled | `tables.enabled: false` removes it |
| 2. Move the visitors | `serve: tables` | Changes the Service's selector and nothing else | `serve: editions`, at once, as long as the old copies run |
| 3. Stop the old one | `editions.replicaCount: 0`, and in the same change `editions.image` and `editions.reader` of the new release | Stops the old pods. The new images start nothing yet | `editions.replicaCount: 1`. Wait until the pod is ready, about a minute. Only then `serve: editions`, in a second merge, or visitors get errors for that minute |

**Why step 3 changes the images.** The old pods take files of up to 4,000,000
bytes and only a guide with at least one checked dish. The guide can outgrow that
in its tables. The old site's program in the new release takes 16,000,000 bytes
and any guide. Until step 3 nothing changes in the tables, so the old pods are
good enough until then.

Going back only moves visitors. The old site doesn't have what was published
in the tables since. The same document says how to bring that along, and that
comes first.

### While the new pods wait

A pod that isn't ready can wait as long as it has to. After
`tables.progressDeadlineSeconds` Kubernetes reports that the rollout made no
progress. It stops nothing and rolls nothing back, and when the pods become
ready later, the rollout counts as complete. Argo CD shows the whole
application as `Progressing` until then, and as `Degraded` after it.

Neither holds up other changes. A sync applies only what changed and doesn't
wait until it is healthy. The exception is a sync that also removes an object:
`PruneLast` makes it wait until everything it applied is healthy, and it fails
if one of those is `Degraded`. So don't remove anything together with step 1.

But an application that is `Degraded` for days hides a real fault of today's
site. So take step 1 on the day of the switch or the day before. If the switch
moves, set `tables.replicaCount: 0`. The application is healthy then, and no
connection is used. Set it back to 1 before the tables are filled.

After the switch, set `tables.progressDeadlineSeconds` to 600, the usual value,
so that a release that doesn't start is reported after ten minutes and not
after a day. This restarts no pod.

## Metrics

The web containers of `mcallen-editions` and `mcallen-tables` answer `/metrics`
on ports `editions.metricsPort` and `tables.metricsPort`. The port
is on no Service or Ingress, so the page can't be opened from outside. Any pod in
the cluster can read it. It holds only totals: no searches, places or visitors.
Prometheus finds the pods by their annotations, and the network rule and the
dashboards are in [`helm/garz-observability`](../garz-observability/README.md).

An image from before the app's `--metrics-port` option does not start with it. To
go back to one, empty `editions.metricsPort` in the same change.

## Reviewed suggestions

This is about `mcallen-editions`. For `mcallen-tables`, see
[Before the first step](#before-the-first-step).

Before syncing, provision an immutable Secret in `garz-ai` outside this
repository. Name it `mcallen-conventions-<first 16 lowercase SHA-256 digits>`
and store only `rules.json`. Verify its exact bytes against the independently
approved digest and its edition against the original reviewed guide. Set
`editions.conventionsSha256` to the full approved digest in the web release.

Only the `mcallen-editions` web container receives the read-only file
at `/var/run/secrets/valley-table-conventions/rules.json` (0440), its path
in `VALLEY_TABLE_CONVENTIONS_FILE` and the digest in
`VALLEY_TABLE_CONVENTIONS_SHA256`. The Secret and key are required for
the replacement pod to start. Check the new pod, edition and search results
directly. By default the serving guide must match the original bytes.

To retain suggestions across hours updates, verify the original guide,
rules and serving guide with the app's evidence tool. The optional
`editions.conventionsEvidenceSha256` binds the rules digest, the full
original guide digest and all guide data except the top-level `updated`
field and each restaurant's `hours`. Only the editions web container gets
`VALLEY_TABLE_CONVENTIONS_EVIDENCE_SHA256`. A mismatch disables suggestions.

Clear the evidence digest to restore the exact guide check. Set
`editions.conventionsSha256` to `""` to withdraw the mount and all three
variables, even if an evidence digest remains. Wait for rollout before
retiring the Secret.

## Original image release

In the app repository, with registry access:

```sh
git fetch origin main
python3 -B release.py build <40-char-sha>
python3 -B release.py check sha256:<digest> <40-char-sha>
```

Then set `image.digest` to the printed digest and `image.sourceRevision` to the
same commit, in one commit here. The reviewer runs `check` on that pair, which
compares the pushed image with the commit, file by file.

```sh
uv run python -m unittest tests.test_mcallen_chart
helm lint helm/mcallen
helm template mcallen helm/mcallen >/dev/null
```

Rendering requires a complete, well-formed `image.digest` and `image.sourceRevision`,
boolean values for `semantic.enabled`, `jev.enabled`, `hours.enabled` and
`tables.enabled`, a `drive.provider` of `google`, `amazon` or `disabled`, and a
`serve` that names a deployment with copies. Helm cannot tell whether
a digest exists. A wrong one leaves the new pod unable to
pull, and the old pod keeps serving because old objects are kept until the new
pod is healthy.

On the cluster, the pod template carries the annotation
`valley-table.garz.ai/source-revision` with the built SHA.

```sh
kubectl -n garz-ai get deploy mcallen \
  -o jsonpath='{.spec.template.metadata.annotations.valley-table\.garz\.ai/source-revision}'
```

## Rollback

Put `image.digest` and `image.sourceRevision` back to the earlier pair, or
revert the release commit. Images keep their `sha-<commit>` tag, so registry
cleanup does not remove them.

To return to a release from before this chart pinned an image, revert the whole
commit that switched it over.

## Deploy

Argo CD application `argocd/applications/mcallen.yaml` syncs this chart into
`garz-ai`, with the same ingress class, external-dns and cert-manager pattern
as `health-buddy-site`. It prunes old objects only after the new pod is healthy
(`PruneLast=true`), an option that was set on the application before the change
that pinned an image. The image is pulled with the namespace's `regcred` Secret. It runs as
UID/GID 65532 with a read-only root filesystem, no capabilities, RuntimeDefault
seccomp and no service account token. It downloads nothing at start.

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
2. A release image. The release script refuses to build one without the
   search index.

To turn live search off, set `semantic.enabled: false`. That removes both
search key mounts and their environment variables, and the app falls back to
local phrases and presets. The Secrets can be removed afterwards in their own
release.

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

## Around here

`drive.provider` selects one routing service for traffic-aware 10, 15 and
20 minute drives. Use `google` during the free Isochrones Preview. Switch to
`amazon` when Preview ends or charges start, whichever comes first. Use
`disabled` to remove the routing key and keep straight-line miles. This
setting is independent of live search and the hours snapshot.

| Provider | Secret in garz-ai | Server variable for the file |
| --- | --- | --- |
| `google` | `mcallen-google-isochrones` | `VALLEY_TABLE_GOOGLE_ISOCHRONES_KEY_FILE` |
| `amazon` | `mcallen-amazon-location` | `VALLEY_TABLE_AMAZON_LOCATION_KEY_FILE` |

Before switching, provision the chosen credential through `garz-ai-secrets`
in a separate release. Check that the Secret has the key `api-key` without
printing it. Only the web container mounts the selected key, read-only at
`/var/run/secrets/valley-table-drive/api-key` with mode 0440. The optional
mount lets the app keep miles available when the key is absent. The server
reads the key at startup. Roll the web pod after a key rotation or if the
Secret first becomes available after startup.

After the rollout, check `drive.provider` in `/api/guide` (`/api/list` on
`mcallen-tables`) and confirm the prompt names the same provider. A fresh
check requires explicit consent. Old tabs must reload before sharing with the
new provider. No location is sent to a second provider on failure. To roll
back routing alone, set `drive.provider: disabled` and wait for the new web
pod before retiring the old Secret.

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
starts and serves the guide bundled in the image while the object or the key is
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

1. The release script refuses a commit whose `server.py` does not accept
   `--hours-snapshot`.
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
pod, which then serves only the bundled guide. The ConfigMap itself is
left in place and can be deleted separately. Emptying or deleting the ConfigMap
alone does not revert a running pod, which keeps its last good guide until it
restarts.
