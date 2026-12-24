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

   This stops Grafana, takes a snapshot of the volume and copies the file beside
   itself. Then it proves both, before anything is updated: SQLite checks the
   copy, and the snapshot is restored to a throwaway claim and compared with it.
   Go on only when it says `BACKED UP AND PROVED`. It writes a receipt to the
   current folder with the claim, volume, snapshot and checksum. Keep that file: a
   rollback needs it.
3. Sync `garz-observability` at the merged version.
4. Start Grafana, with the image that the sync should have brought:

   ```bash
   python3 scripts/grafana_volume.py --context CONTEXT start grafana/grafana:12.4.18
   ```

   This refuses if the Deployment has any other image or if a helper pod is still
   on the volume.
5. Run the checks below.

To give up before the sync, use `start` with the old image.

### Check

- `/login` opens, and `/api/search` without a login answers 401.
- `/api/health` names the new version.
- The counts and the PostgreSQL number from step 1 are the same.
- A dashboard that reads Prometheus shows data.

### Roll back

1. Revert the version change in Git and merge it, but do not sync yet.
2. Put the backup back. Anything changed in Grafana since then is lost:

   ```bash
   python3 scripts/grafana_volume.py --context CONTEXT restore RECEIPT
   ```

   This stops Grafana and checks the backup against the receipt before it touches
   the database. The updated file stays on the volume, in a folder it names.
3. Sync, then use `start` with the old image, and repeat the checks.

If the volume or the backup on it is damaged, add `--new-claim NAME` to `restore`.
It leaves the volume alone and makes a new claim from the snapshot, checked the
same way. Set `claimName` in `templates/grafana-deployment.yaml` to that name
before you sync.

Each backup leaves a snapshot named `grafana-backup-…` and a file named
`grafana.db.backup-…` on the volume. Delete them once the update has settled.
