#!/usr/bin/env python3
"""Back up Grafana's database before an update, start Grafana again, or go back to a backup.

    grafana_volume.py --context CONTEXT backup
    grafana_volume.py --context CONTEXT start RECEIPT IMAGE
    grafana_volume.py --context CONTEXT restore RECEIPT --new-claim NAME

Grafana keeps everything in one SQLite file on one claim. `backup` stops Grafana, takes a snapshot of the volume, proves
it on a throwaway claim and writes a receipt with the file's checksum. `restore` makes a new claim from that snapshot.
Nothing here writes to a volume that Grafana has used.

`start` is a command of its own because Argo leaves a stopped Grafana stopped. It starts only the exact file in the
receipt, so never one that another version has changed or that a restore did not finish.

The first failed check stops everything. The chart's README says when to run each command.
"""

from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

NAMESPACE = "monitoring"
DEPLOYMENT = "splattop-prod-grafana"
SNAPSHOT_CLASS = "do-block-storage"
LASTING_CLASS = "do-block-storage-retain"  # for the claim that Grafana goes back to
HELPER = {"app.kubernetes.io/name": "grafana-volume-helper"}
# The Python image this chart already runs. Grafana's own image can't check a SQLite file.
HELPER_IMAGE = "docker.io/library/python@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534"
POD_CHECK = Path(__file__).with_name("grafana_volume_pod.py")
PATIENCE = 300  # seconds for a pod to stop, a snapshot to be ready, or a helper to finish
PAUSE = 2
# What to do after a command stopped, whatever stopped it.
ADVICE = {
    "backup": f"Nothing was written or updated. If Grafana is stopped, bring it back before any sync, once no helper pod is left:\n"
              f"  kubectl --context {{context}} -n {NAMESPACE} scale deployment/{DEPLOYMENT} --replicas=1",
    "start": "If Grafana is running but does not get ready, read its log. The README's rollback goes back to the backup.",
    "restore": "Nothing was written to the old volume. To try again, give another claim name.",
}


class Stop(Exception):
    """A step failed or a check didn't hold. Nothing after it ran."""


class Cluster:
    """kubectl against one named context. A failed command stops the run."""

    def __init__(self, context: str):
        self.prefix = ["kubectl", "--context", context, "-n", NAMESPACE]

    def run(self, *args: str, stdin: str | None = None) -> str:
        done = subprocess.run([*self.prefix, *args], input=stdin, capture_output=True, text=True)
        if done.returncode:
            raise Stop(f"kubectl {' '.join(args[:3])}: {done.stderr.strip()}")
        return done.stdout

    def get(self, *args: str) -> dict:
        return json.loads(self.run("get", *args, "-o", "json"))

    def create(self, manifest: dict) -> dict:
        """Create an object and return it as the cluster made it. An existing name is an error, never reused."""
        made = json.loads(self.run("create", "-f", "-", "-o", "json", stdin=json.dumps(manifest)))
        if made["metadata"]["name"] != manifest["metadata"]["name"] or not made["metadata"].get("uid"):
            raise Stop(f"the cluster did not confirm {manifest['kind']} {manifest['metadata']['name']}")
        return made

    def same(self, kind: str, made: dict) -> dict:
        """The object now, which must still be the one that was made."""
        now = self.get(kind, made["metadata"]["name"])
        if now["metadata"]["uid"] != made["metadata"]["uid"]:
            raise Stop(f"{kind} {made['metadata']['name']} was replaced by another object")
        return now

    def delete(self, kind: str, made: dict) -> None:
        self.same(kind, made)
        self.run("delete", kind, made["metadata"]["name"], "--wait=true", f"--timeout={PATIENCE}s")

    def pods(self, wanted) -> list[str]:
        return [pod["metadata"]["name"] for pod in self.get("pods")["items"] if wanted(pod)]


def say(message: str) -> None:
    print(message, flush=True)


def until(what: str, look):
    """Look again until there is an answer, for as long as PATIENCE."""
    deadline = time.monotonic() + PATIENCE
    while True:
        answer = look()
        if answer:
            return answer
        if time.monotonic() > deadline:
            raise Stop(f"gave up waiting for {what}")
        time.sleep(PAUSE)


def labelled(labels: dict):
    return lambda pod: labels.items() <= pod["metadata"].get("labels", {}).items()


def mounts(claim: str):
    return lambda pod: any(volume.get("persistentVolumeClaim", {}).get("claimName") == claim for volume in pod["spec"]["volumes"])


class Grafana:
    """What the Deployment says about Grafana now. The helper pods copy its user, group and node pool."""

    def __init__(self, cluster: Cluster):
        spec = cluster.get("deployment", DEPLOYMENT)["spec"]
        self.replicas = spec["replicas"]
        self.labels = spec["selector"]["matchLabels"]
        self.pod = spec["template"]["spec"]
        self.container = self.pod["containers"][0]
        self.image = self.container["image"]
        [self.claim] = [v["persistentVolumeClaim"]["claimName"] for v in self.pod["volumes"] if "persistentVolumeClaim" in v]


def stop_grafana(cluster: Cluster, grafana: Grafana) -> None:
    say(f"Stopping Grafana ({grafana.image})")
    cluster.run("scale", f"deployment/{DEPLOYMENT}", "--replicas=0")
    until("Grafana to stop", lambda: not cluster.pods(labelled(grafana.labels)))
    require_free(cluster, grafana.claim)


def require_free(cluster: Cluster, claim: str) -> None:
    """No helper pod may remain, and nothing else may have the volume mounted."""
    left = sorted({*cluster.pods(labelled(HELPER)), *cluster.pods(mounts(claim))})
    if left:
        raise Stop(f"these pods must be gone first: {', '.join(left)}")


def check_database(cluster: Cluster, grafana: Grafana, claim: str, *expected: str) -> dict:
    """Check the database on a claim from a pod that can only read it. Returns its checksum and size."""
    user = grafana.container["securityContext"]
    pod = cluster.create({
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": f"grafana-volume-{secrets.token_hex(4)}", "namespace": NAMESPACE, "labels": HELPER},
        "spec": {
            "restartPolicy": "Never", "automountServiceAccountToken": False,
            "nodeSelector": grafana.pod.get("nodeSelector", {}),
            "securityContext": {**grafana.pod["securityContext"], "runAsUser": user["runAsUser"], "runAsGroup": user["runAsGroup"]},
            "containers": [{
                "name": "check", "image": HELPER_IMAGE, "workingDir": "/volume",
                "command": ["python3", "-IB", "-c", POD_CHECK.read_text(encoding="utf-8"), *expected],
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                "resources": {"requests": {"cpu": "10m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
                "volumeMounts": [{"name": "volume", "mountPath": "/volume", "readOnly": True}],
            }],
            "volumes": [{"name": "volume", "persistentVolumeClaim": {"claimName": claim}}],
        },
    })
    name = pod["metadata"]["name"]
    try:
        phase = until(f"pod {name} to finish", lambda: finished(cluster.same("pod", pod)))
        lines = cluster.run("logs", name).strip().splitlines()
    finally:
        cluster.delete("pod", pod)
    report = json.loads(lines[-1]) if lines and lines[-1].startswith("{") else {"stopped": "\n".join(lines) or "it said nothing"}
    if phase != "Succeeded" or "stopped" in report:
        raise Stop(f"the check of {claim}: {report.get('stopped', report)}")
    return report


def finished(pod: dict) -> str | None:
    phase = pod["status"]["phase"]
    return phase if phase in ("Succeeded", "Failed") else None


def take_snapshot(cluster: Cluster, claim: str, name: str) -> dict:
    made = cluster.create({
        "apiVersion": "snapshot.storage.k8s.io/v1", "kind": "VolumeSnapshot", "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {"volumeSnapshotClassName": SNAPSHOT_CLASS, "source": {"persistentVolumeClaimName": claim}},
    })
    return until(f"snapshot {name}", lambda: ready_snapshot(cluster.same("volumesnapshot", made)))


def ready_snapshot(snapshot: dict) -> dict | None:
    status = snapshot.get("status", {})
    if status.get("error"):
        raise Stop(f"the snapshot failed: {status['error'].get('message')}")
    return snapshot if status.get("readyToUse") and status.get("boundVolumeSnapshotContentName") else None


def claim_from_snapshot(cluster: Cluster, snapshot: str, name: str, storage_class: str, size: str) -> dict:
    return cluster.create({
        "apiVersion": "v1", "kind": "PersistentVolumeClaim", "metadata": {"name": name, "namespace": NAMESPACE},
        "spec": {"storageClassName": storage_class, "accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": size}},
                 "dataSource": {"apiGroup": "snapshot.storage.k8s.io", "kind": "VolumeSnapshot", "name": snapshot}},
    })


def backup(cluster: Cluster, folder: Path) -> None:
    grafana = Grafana(cluster)
    claim = cluster.get("pvc", grafana.claim)
    volume = cluster.get("pv", claim["spec"]["volumeName"])
    if claim["status"]["phase"] != "Bound" or volume["spec"]["claimRef"]["uid"] != claim["metadata"]["uid"]:
        raise Stop(f"claim {grafana.claim} is not bound to its volume")
    size = claim["status"]["capacity"]["storage"]
    attempt = f"{datetime.now(timezone.utc):%Y%m%d%H%M%S}-{secrets.token_hex(2)}"

    stop_grafana(cluster, grafana)
    say("Checking the database")
    database = check_database(cluster, grafana, grafana.claim)
    say("Taking a snapshot of the volume")
    snapshot = take_snapshot(cluster, grafana.claim, f"grafana-backup-{attempt}")
    say("Restoring the snapshot to a throwaway claim and checking the database there")
    test = claim_from_snapshot(cluster, snapshot["metadata"]["name"], f"grafana-backup-test-{attempt}", claim["spec"]["storageClassName"], size)
    check_database(cluster, grafana, test["metadata"]["name"], database["sha256"])
    cluster.delete("pvc", test)

    receipt = {
        "attempt": attempt, "image": grafana.image, **database,
        "claim": grafana.claim, "claim_uid": claim["metadata"]["uid"], "size": size,
        "volume": volume["metadata"]["name"], "reclaim_policy": volume["spec"]["persistentVolumeReclaimPolicy"],
        "snapshot": snapshot["metadata"]["name"], "snapshot_uid": snapshot["metadata"]["uid"],
        "snapshot_content": snapshot["status"]["boundVolumeSnapshotContentName"],
    }
    path = folder / f"grafana-backup-{attempt}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(receipt, file, indent=2)
    say(json.dumps(receipt, indent=2))
    say(f"BACKED UP AND PROVED. Keep {path}. Grafana is stopped: sync now, then run start with this receipt and the new image.")


def start(cluster: Cluster, receipt: dict, image: str) -> None:
    grafana = Grafana(cluster)
    if grafana.image != image:
        raise Stop(f"the Deployment has {grafana.image}, not {image}. Sync the right version first")
    if grafana.replicas:
        raise Stop("Grafana is not stopped")
    require_free(cluster, grafana.claim)
    say(f"Checking that {grafana.claim} holds the database in the receipt")
    check_database(cluster, grafana, grafana.claim, receipt["sha256"])
    say(f"Starting Grafana ({image})")
    cluster.run("scale", f"deployment/{DEPLOYMENT}", "--replicas=1")
    pod = until("Grafana to be ready", lambda: ready_pod(cluster, grafana))
    status = pod["status"]["containerStatuses"][0]
    say(f"STARTED. {pod['metadata']['name']} is ready on {status['imageID']} with {status['restartCount']} restarts. Now run the README's checks.")


def ready_pod(cluster: Cluster, grafana: Grafana) -> dict | None:
    for pod in filter(labelled(grafana.labels), cluster.get("pods")["items"]):
        if any(c["type"] == "Ready" and c["status"] == "True" for c in pod.get("status", {}).get("conditions", [])):
            return pod
    return None


def restore(cluster: Cluster, receipt: dict, new_claim: str) -> None:
    grafana = Grafana(cluster)
    snapshot = ready_snapshot(cluster.get("volumesnapshot", receipt["snapshot"]))
    found = snapshot and (snapshot["metadata"]["uid"], snapshot["status"]["boundVolumeSnapshotContentName"])
    if found != (receipt["snapshot_uid"], receipt["snapshot_content"]):
        raise Stop(f"snapshot {receipt['snapshot']} is not the recorded one")
    stop_grafana(cluster, grafana)
    say(f"Making claim {new_claim} from {receipt['snapshot']} and checking the database there")
    claim_from_snapshot(cluster, receipt["snapshot"], new_claim, LASTING_CLASS, receipt["size"])
    check_database(cluster, grafana, new_claim, receipt["sha256"])
    say(f"READY. Grafana is stopped: in one change, set claimName in templates/grafana-deployment.yaml to {new_claim} "
        f"and go back to {receipt['image']}. Sync it, then run start with that image.")


def read_receipt(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--context", required=True, help="kubectl context of the cluster")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup", help="stop Grafana, take a snapshot and prove it")
    go = commands.add_parser("start", help="start a stopped Grafana on one exact image and database")
    go.add_argument("receipt", type=read_receipt)
    go.add_argument("image")
    back = commands.add_parser("restore", help="stop Grafana and make a new claim from the snapshot")
    back.add_argument("receipt", type=read_receipt)
    back.add_argument("--new-claim", required=True, metavar="NAME")
    args = parser.parse_args(argv)
    cluster = Cluster(args.context)
    try:
        if args.command == "backup":
            backup(cluster, Path.cwd())
        elif args.command == "start":
            start(cluster, args.receipt, args.image)
        else:
            restore(cluster, args.receipt, args.new_claim)
    except Stop as reason:
        for stop in (reason.__context__, reason):  # a failed check, and then a helper pod that would not go
            if isinstance(stop, Stop):
                print(f"STOPPED: {stop}", file=sys.stderr)
        print(ADVICE[args.command].format(context=args.context), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
