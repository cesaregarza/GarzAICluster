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
  nothing live; the manual sync does. Argo also leaves the scale-down below alone.
- One pod at a time can mount the claim, so Grafana is down from step 2 until
  the sync in step 5 is healthy. Prometheus and Alertmanager keep running.

### Back up and update

1. Sign in and note the counts under **Administration > General > Stats and
   license**.

2. Stop Grafana, so the file is at rest:

   ```bash
   kubectl -n monitoring scale deployment/splattop-prod-grafana --replicas=0
   kubectl -n monitoring wait pod --for=delete --timeout=120s \
     -l app.kubernetes.io/instance=splattop-prod,app.kubernetes.io/component=grafana
   ```

3. Snapshot the volume and wait until `READYTOUSE` is `true`. This copy survives
   the loss of the volume:

   ```bash
   kubectl create -f - <<'EOF'
   apiVersion: snapshot.storage.k8s.io/v1
   kind: VolumeSnapshot
   metadata:
     generateName: splattop-prod-grafana-storage-
     namespace: monitoring
   spec:
     volumeSnapshotClassName: do-block-storage
     source:
       persistentVolumeClaimName: splattop-prod-grafana-storage
   EOF
   kubectl -n monitoring get volumesnapshot
   ```

4. Copy the file beside itself. This copy is the quick way back. Use the image of
   the new version, so the node already has it for the next step:

   ```bash
   kubectl create -f - <<'EOF'
   apiVersion: v1
   kind: Pod
   metadata:
     name: grafana-db-copy
     namespace: monitoring
   spec:
     restartPolicy: Never
     nodeSelector:
       doks.digitalocean.com/node-pool: pool-garz-ai
     securityContext:
       runAsNonRoot: true
       runAsUser: 472
       runAsGroup: 472
       fsGroup: 472
       seccompProfile:
         type: RuntimeDefault
     containers:
       - name: copy
         image: grafana/grafana:12.4.18
         workingDir: /var/lib/grafana
         command: ["sh", "-c", 'cp -p "$0" "$1" && cmp "$0" "$1" && ls -l "$0" "$1"']
         args: ["grafana.db", "grafana.db.before-update"]
         securityContext:
           allowPrivilegeEscalation: false
           capabilities:
             drop: ["ALL"]
         volumeMounts:
           - name: storage
             mountPath: /var/lib/grafana
     volumes:
       - name: storage
         persistentVolumeClaim:
           claimName: splattop-prod-grafana-storage
   EOF
   kubectl -n monitoring wait pod/grafana-db-copy --timeout=180s \
     --for=jsonpath='{.status.phase}'=Succeeded
   kubectl -n monitoring logs grafana-db-copy
   kubectl -n monitoring delete pod grafana-db-copy
   ```

5. Sync `garz-observability` at the merged version. The sync also brings Grafana
   back to one replica.

### Check

- `/login` opens, and `/api/search` without a login answers 401.
- `/api/health` names the new version.
- The counts from step 1 are unchanged.
- One dashboard that reads PostgreSQL and one that reads Prometheus show data.

### Roll back

1. Revert the version change in Git and merge it, but do not sync yet.
2. Stop Grafana as in step 2 above.
3. Run the pod from step 4 with its two `args` swapped. Anything changed in
   Grafana since the backup is lost.
4. Sync, then repeat the checks.

If the volume itself is damaged, create a claim with the snapshot as its
`dataSource` and copy `grafana.db` from there.
