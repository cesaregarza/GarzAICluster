# Garz Observability Helm Chart

This chart deploys the cluster-level Prometheus, Grafana, and Alertmanager stack
for GarzAICluster.

## Cutover Notes

The chart currently preserves the live `splattop-prod` object name prefix and
`app.kubernetes.io/name=splattop` / `app.kubernetes.io/instance=splattop-prod`
selector labels. That lets Argo move ownership out of the SplatTop app chart
without renaming the Prometheus StatefulSet or Grafana PVC. CES-257 owns the
explicit state-preserving PV/PVC migration and any later selector cleanup.

## Production

The `garz-observability` Argo application renders this chart with
`values-prod.yaml` into the `monitoring` namespace. It keeps the existing
annotation-based `kubernetes-pods` Prometheus scrape config, alert rules,
Grafana dashboards, Grafana ingress, Alertmanager, network policies, and PDBs.
Production also enables kube-state-metrics cluster-wide and Prometheus kubelet
scrapes through the Kubernetes API server. That gives Prometheus the historical
container CPU/memory usage series plus Kubernetes request/limit metadata needed
for reservation right-sizing. Metrics Server remains useful for live
`kubectl top` and autoscalers, but it is not the historical store.

Multi-day diagnostic and right-sizing queries must follow
[`prometheus-historical-query-safety.md`](../../docs/runbooks/prometheus-historical-query-safety.md).
That path uses bounded recording series and offline summaries; raw historical
joins are not supported.

Required pre-existing secrets:

- `grafana-admin-credentials`
- `alertmanager-config` unless `monitoring.alertmanager.config.create` is true

Render locally:

```bash
helm template garz-observability ./helm/garz-observability -n monitoring -f ./helm/garz-observability/values-prod.yaml
```

## Grafana's addresses

Grafana answers at `https://grafana.garz.ai` and asks for a login. The old
address, `grafana.splat.top`, still reaches the same Grafana, which sends every
request to the same path on `serverDomain`. Each address has its own certificate.

Grafana gives its own counters at `/metrics` without a login. Prometheus reads
them inside the cluster. From outside, that path leads to the login page.

`auth.publicDashboards` is off, so a dashboard shared as public asks for a login
too. The share itself is kept, and works again if the setting is turned on.

## Dashboards

The files in `files/grafana/dashboards` fill two Grafana folders:

- **Archive** holds the splat.top dashboards. That site is shut down.
- **Valley Table** holds six linked pages on the restaurant guide, one for each file
  in `valley-table`. Start with the page of the same name.

Changing a file replaces whatever was edited in Grafana. The edited version stays
in the dashboard's version history. Dashboards made by hand are never touched.

### Valley Table

- The guide's own numbers, named `valley_table_…`, come from port 9109 of its live
  web pods. `metricsEgress` in `values-prod.yaml` lets Prometheus reach that port.
- Memory, CPU, restarts and readiness come from the cluster, and so do the endpoints that
  its visitors are sent to.
- `files/prometheus/valley-table.yaml` holds the alerts and the records.
  `tests/valley-table-*.test.yaml` try them out.

**Merging a change to the pages or the rules changes nothing live.** That takes a sync of
`garz-observability`, which has no automatic one. If the rules changed, the sync also
restarts Prometheus. To see that it uses the new ones, open its own list and compare it
with the file:

```bash
kubectl -n monitoring port-forward service/prometheus 9090:9090
# then open http://localhost:9090/rules
```

To add a page, put a file with the tag `valley-table` in the folder. A sync shows it
without a restart. A colored tile needs orange as its first threshold. Grafana takes that
color when a value is missing, and green when there is no threshold.

**The site has two deployments, and everything here reads both.** `mcallen-editions` takes
in whole editions of the guide. `mcallen-tables` reads the restaurants from the database's
tables and counts approved changes instead of editions. Either may run alone, and both run
while the visitors move from one to the other, or back. Some numbers have another name on
each. `scripts/valley_table_names.py` has the pairs.

- A new query on such a number needs both names. The tests fail without the second.
- Editions and approved changes are never compared with each other.
- Tests for both are written once, for `mcallen-editions`. `validate_prometheus_config.py`
  runs them again with the other names. `tests/valley-table-switch.test.yaml` has what only
  `mcallen-tables` can do, and a whole move of the visitors and back.
- The cluster's Service `mcallen` sends the visitors to one of them. Whether the site is
  down follows that Service, so a ready copy that waits beside the site can't hide an
  outage.
- Everything else counts a ready copy of either, because the one that waits may get the
  visitors next.

**The endpoints cost little memory.** kube-state-metrics reads the endpoint slices of every
Service, because it can't be limited to one. `metric_denylist` in `values.yaml` keeps one of
its metrics on them, with one series for each address.

- Its heap grew by about 0.1 MiB for 100 slices and 0.6 MiB for 1,000. Its limit is 128 MiB.
- Prometheus grew by about 10 KiB for each series, so by about 1 MiB for 100 slices. Four
  readings gave between 4 and 18 KiB.
- Both were measured with the pinned versions on a throwaway Kubernetes API.
  `kubectl get endpointslices -A --no-headers | wc -l` counts the slices of the live one.
- Of that metric's conditions only `ready` can be trusted. kube-state-metrics v2.19.1 mixes
  up `serving`, `terminating` and `hostname`.

**Use the records for anything about the running copies.** Every release has two for a
while, and a maximum over both lets a healthy copy hide the other. The pages and the alerts
both read these records. The last three look at each copy by its name:

- `site:valley_table_endpoints_ready:count` is how many ready addresses the Service
  `mcallen` has. At 0 the pages and the alert call the site down. A copy can have more than
  one address, so only 0 or not matters.
- `site:valley_table_copies_ready:count` is how many ready copies the cluster reports,
  whether visitors reach them or not. No page or alert reads it, but the next one starts
  from it.
- `site:valley_table_copies_unread:count` is how many of them didn't give Prometheus all
  their numbers.
- `site:valley_table_copies_behind:count` is how many of them have trouble with the newest
  guide. They serve an older one, hold back the newest version of a restaurant, no longer
  look for changes, or name a problem.

They are 0 only when that is certain. When nobody knows they have no value, and then the
alert on missing numbers fires too. `scripts/verify_valley_table_copies.py` tries every
situation of two copies of one deployment against a plain definition of the three on
copies. For a copy of each it leaves out pages with several faults at once.

The problems that ready copies name are in `reason:valley_table_problem:max`, and the alert
puts them into its text. The site's code chooses those names, so no rule lists them. Guide
data has a readable name for each one it knows, and shows a new one as the site calls it.

**Use the records for charts of requests and response times.** Each release starts
about 460 new series, so adding up two weeks of them takes 7 to 14 seconds for one
chart. `route:valley_table_requests:increase15s` and
`route:valley_table_request_seconds:p95_1h` keep one line for each kind of page.
With them, every page was loaded over 14 made-up days of four releases each, on a
Prometheus with the live limits. The slowest answer took about 5 seconds, and
Prometheus grew by about 80 MiB.

The request numbers are estimates, added up from rates over five minutes. They include
bots, page files and AI assistants, so they are not people. Each point of a response
time covers the hour before it.

If a panel says "No data" or "Not known":

- **Everything except Running copies:** look at the Alerts page. When Site numbers says
  "Not all read", a ready pod doesn't serve the port or leaves numbers out, or the network
  rule is missing. When Cluster report says "Not read", kube-state-metrics is the cause.
- **Live site:** `kube_endpointslice_endpoints` is missing.
- **Older copy:** `kube_deployment_status_replicas_available` is missing.
- **The dashed lines under Memory:** `kube_pod_container_resource_limits` is missing.

## Updating Grafana

Grafana keeps its users, dashboards, data sources and public links in one SQLite
file, `grafana.db`, on the claim `splattop-prod-grafana-storage`. A new release
changes that file the first time it starts, so back it up first.

- `garz-observability` has no automatic sync. Merging a new version changes
  nothing live.
- Argo ignores the number of replicas. **A sync does not start a stopped
  Grafana.** The `start` command below does.
- Grafana is down from step 2 to step 4. Prometheus and Alertmanager keep
  running.

The three commands are in [`scripts/grafana_volume.py`](../../scripts/grafana_volume.py).
They need `kubectl`, Python 3 and the name of the cluster's context. Each stops at
the first check that fails and says why.

### Update

1. Sign in. Write down the counts under **Administration > General > Stats and
   license**, and one number from a PostgreSQL panel over a fixed time range,
   such as a past month.
2. Back up:

   ```bash
   python3 scripts/grafana_volume.py --context CONTEXT backup
   ```

   This stops Grafana, checks its database with SQLite and takes a snapshot of the
   volume. Then it restores the snapshot to a throwaway claim and checks that the
   database there is the same file. Go on only when it says `BACKED UP AND PROVED`.
   It writes a receipt to the current folder. Keep that file: every step after
   this one needs it.
3. Sync `garz-observability` at the merged version.
4. Start Grafana, with the image that the sync should have brought:

   ```bash
   python3 scripts/grafana_volume.py --context CONTEXT start RECEIPT grafana/grafana:12.4.18
   ```

   This refuses if the Deployment has any other image, if a helper pod is still
   there, or if the database is not the one in the receipt.
5. Run the checks below.

To give up before the sync, use `start` with the old image. If `backup` itself
stops, nothing has changed, and it prints the command that brings Grafana back.

### Check

- `/login` opens, and `/api/search` without a login answers 401.
- `/api/health` names the new version.
- The counts and the PostgreSQL number from step 1 are the same.
- A dashboard that reads Prometheus shows data.

### Roll back

Anything changed in Grafana since the backup is lost. The updated volume is never
written to, so it stays as it is.

1. Make a new claim from the snapshot. `NAME` is any name that is not taken:

   ```bash
   python3 scripts/grafana_volume.py --context CONTEXT restore RECEIPT --new-claim NAME
   ```

   This stops Grafana, makes the claim and checks that the database there is the
   one in the receipt. If it is cut off, run it again with another name.
2. In one change, revert the version and set `claimName` in
   `templates/grafana-deployment.yaml` to `NAME`. Merge it and sync.
3. Use `start` with the receipt and the old image, and repeat the checks. It
   refuses the old volume, because the new version has changed the database there.

Each backup leaves a snapshot named `grafana-backup-…`. It is the only way back, so
delete it only once the update has settled.
