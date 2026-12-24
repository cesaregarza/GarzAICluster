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
- Memory, CPU, restarts and readiness come from the cluster.
- `files/prometheus/valley-table.yaml` holds the alerts and two records.
  `tests/valley-table-*.test.yaml` try them out.

To add a page, put a file with the tag `valley-table` in the folder. A sync shows it
without a restart.

**Use the records for charts of requests and response times.** Each release starts
about 460 new series, so adding up two weeks of them takes 7 to 14 seconds for one
chart. `route:valley_table_requests:increase15s` and
`route:valley_table_request_seconds:p95_1h` keep one line for each kind of page.
With them, every page was loaded over 14 made-up days of four releases each, on a
Prometheus with the live limits. The slowest answer took about 4 seconds, and
Prometheus grew by less than 80 MiB.

If a panel says "No data":

- **Everything except Running copies:** look at Site numbers on the Alerts page. "Not
  read" or no value means that the live pods don't serve the port, or that the
  network rule is missing.
- **Live site and Older copy:** `kube_deployment_status_replicas_available` is missing.
- **The dashed lines under Memory:** `kube_pod_container_resource_limits` is missing.

## Updating Grafana

Grafana keeps its users, dashboards, data sources and public links in one SQLite
file, `grafana.db`, on the claim `splattop-prod-grafana-storage`. A new release
changes that file the first time it starts, so back it up first.

- `garz-observability` has no automatic sync. Merging a new version changes
  nothing live.
- Argo ignores the number of replicas. **A sync does not start a stopped
  Grafana.** You start it yourself.
- Grafana is down from step 2 to step 6, because the file has to be at rest.
  Prometheus and Alertmanager keep running.

Run everything in one shell, starting with this:

```bash
VERSION=12.4.18         # the version you are installing
BACKUP=before-$VERSION  # a new name for every backup

# on_volume COMMAND [CLAIM] runs one command on a claim and removes its pod.
on_volume() {
  kubectl create -f - <<EOF || return
apiVersion: v1
kind: Pod
metadata:
  name: grafana-volume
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
    - name: shell
      image: grafana/grafana:$VERSION
      workingDir: /var/lib/grafana
      command: ["sh", "-c", "$1"]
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
        claimName: ${2:-splattop-prod-grafana-storage}
EOF
  kubectl -n monitoring wait pod/grafana-volume --timeout=180s \
    --for=jsonpath='{.status.phase}'=Succeeded
  local result=$?
  kubectl -n monitoring logs grafana-volume
  kubectl -n monitoring delete pod grafana-volume
  [ $result = 0 ] && echo "DONE" || { echo "FAILED, stop here"; return 1; }
}
```

### Back up and update

1. Sign in. Write down the counts under **Administration > General > Stats and
   license**, and one number from a PostgreSQL panel over a fixed time range,
   such as a past month.

2. Stop Grafana:

   ```bash
   kubectl -n monitoring scale deployment/splattop-prod-grafana --replicas=0
   kubectl -n monitoring wait pod --for=delete --timeout=120s \
     -l app.kubernetes.io/instance=splattop-prod,app.kubernetes.io/component=grafana
   ```

3. Snapshot the volume. This copy survives the loss of the volume:

   ```bash
   kubectl create -f - <<EOF
   apiVersion: snapshot.storage.k8s.io/v1
   kind: VolumeSnapshot
   metadata:
     name: grafana-$BACKUP
     namespace: monitoring
   spec:
     volumeSnapshotClassName: do-block-storage
     source:
       persistentVolumeClaimName: splattop-prod-grafana-storage
   EOF
   kubectl -n monitoring wait volumesnapshot/grafana-$BACKUP --timeout=300s \
     --for=jsonpath='{.status.readyToUse}'=true
   ```

4. Copy the file beside itself, and write down its checksum. This fails if
   Grafana left a journal behind or if the backup already exists:

   ```bash
   on_volume "df -h . && ls -l && [ ! -e grafana.db-journal ] && [ ! -e grafana.db-wal ] \
     && [ ! -e grafana.db.$BACKUP ] && cp -p grafana.db grafana.db.$BACKUP \
     && sha256sum grafana.db grafana.db.$BACKUP"
   ```

5. Sync `garz-observability` at the merged version. If anything above failed,
   skip this step: step 6 then brings the old version back.

6. Start Grafana. The first command must say that the pod is not found:

   ```bash
   kubectl -n monitoring get pod grafana-volume
   kubectl -n monitoring scale deployment/splattop-prod-grafana --replicas=1
   kubectl -n monitoring rollout status deployment/splattop-prod-grafana --timeout=300s
   ```

7. Run the checks below.

8. Prove the snapshot on a throwaway claim. The checksum must be the one from
   step 4:

   ```bash
   kubectl create -f - <<EOF
   apiVersion: v1
   kind: PersistentVolumeClaim
   metadata:
     name: grafana-snapshot-test
     namespace: monitoring
   spec:
     storageClassName: do-block-storage
     accessModes: ["ReadWriteOnce"]
     resources:
       requests:
         storage: 5Gi
     dataSource:
       apiGroup: snapshot.storage.k8s.io
       kind: VolumeSnapshot
       name: grafana-$BACKUP
   EOF
   on_volume "sha256sum grafana.db" grafana-snapshot-test
   kubectl -n monitoring delete pvc grafana-snapshot-test
   ```

### Check

- `/login` opens, and `/api/search` without a login answers 401.
- `/api/health` names the new version.
- The counts and the PostgreSQL number from step 1 are the same.
- A dashboard that reads Prometheus shows data.

### Roll back

1. Revert the version change in Git and merge it, but do not sync yet.
2. Stop Grafana as in step 2 above.
3. Put the backup back. Anything changed in Grafana since the backup is lost. The
   updated file is kept in a folder beside it:

   ```bash
   on_volume "mkdir replaced-$BACKUP && mv grafana.db replaced-$BACKUP/ \
     && (mv grafana.db-* replaced-$BACKUP/ 2>/dev/null || true) \
     && cp -p grafana.db.$BACKUP grafana.db && sha256sum grafana.db grafana.db.$BACKUP"
   ```

4. Sync, start Grafana as in step 6 above, and repeat the checks.

If the volume itself is damaged, do not write to it. Create a claim that stays
from the snapshot, as in step 8 above but with the class
`do-block-storage-retain`, and set `claimName` in
`templates/grafana-deployment.yaml` to its name.
