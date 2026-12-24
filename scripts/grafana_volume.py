#!/usr/bin/env python3
"""Back up Grafana's database before an update, start Grafana again, or put a backup back.

    grafana_volume.py --context CONTEXT backup
    grafana_volume.py --context CONTEXT start IMAGE
    grafana_volume.py --context CONTEXT restore RECEIPT [--new-claim NAME]

Grafana keeps everything in one SQLite file on one claim. `backup` stops Grafana, takes a snapshot of the volume and a
copy of the file beside it, and proves both before anything is updated. It writes a receipt that `restore` needs.
`start` is a command of its own because Argo leaves a stopped Grafana stopped. It refuses to start the wrong version or
to share the volume with a helper pod. Every name is new for each attempt, and the first failed check stops everything.

The chart's README says when to run each one.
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
LASTING_CLASS = "do-block-storage-retain"  # for a claim that replaces a damaged one
HELPER = {"app.kubernetes.io/name": "grafana-volume-helper"}
# The Python image this chart already runs. Grafana's own image can't check a SQLite file.
HELPER_IMAGE = "docker.io/library/python@sha256:9534e5a8e315485d4061ed659af0fd78a284c015f9b73661b41d6bab25604534"
POD_STEPS = Path(__file__).with_name("grafana_volume_pod.py")
PATIENCE = 300  # seconds for a pod to stop, a snapshot to be ready, or a helper to finish
PAUSE = 2
# What to do after a command stopped, whatever stopped it.
ADVICE = {
    "backup": "Nothing was updated. If Grafana is stopped, start with the image it had brings it back.",
    "start": "If Grafana is running but does not get ready, read its log and then roll back as the README says.",
    "restore": "Do not start Grafana until a restore has succeeded. If the backup on the volume is bad, --new-claim NAME uses the snapshot.",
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


def on_volume(cluster: Cluster, grafana: Grafana, claim: str, *command: str) -> dict:
    """Run one file step on a claim and return its report. Its pod is gone afterwards."""
    user = grafana.container["securityContext"]
    pod = cluster.create({
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": f"grafana-volume-{secrets.token_hex(4)}", "namespace": NAMESPACE, "labels": HELPER},
        "spec": {
            "restartPolicy": "Never", "automountServiceAccountToken": False,
            "nodeSelector": grafana.pod.get("nodeSelector", {}),
            "securityContext": {**grafana.pod["securityContext"], "runAsUser": user["runAsUser"], "runAsGroup": user["runAsGroup"]},
            "containers": [{
                "name": "steps", "image": HELPER_IMAGE, "workingDir": "/volume",
                "command": ["python3", "-IB", "-c", POD_STEPS.read_text(encoding="utf-8"), *command],
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]}},
                "resources": {"requests": {"cpu": "10m", "memory": "64Mi"}, "limits": {"memory": "256Mi"}},
                "volumeMounts": [{"name": "volume", "mountPath": "/volume"}],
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
        raise Stop(f"{command[0]} on {claim}: {report.get('stopped', report)}")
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
    say("Taking a snapshot of the volume")
    snapshot = take_snapshot(cluster, grafana.claim, f"grafana-backup-{attempt}")
    say("Copying the database and checking the copy")
    copied = on_volume(cluster, grafana, grafana.claim, "backup", f"grafana.db.backup-{attempt}")
    say("Restoring the snapshot to a throwaway claim and comparing")
    test = claim_from_snapshot(cluster, snapshot["metadata"]["name"], f"grafana-backup-test-{attempt}", claim["spec"]["storageClassName"], size)
    on_volume(cluster, grafana, test["metadata"]["name"], "check", "grafana.db", copied["sha256"])
    cluster.delete("pvc", test)

    receipt = {
        "attempt": attempt, "image": grafana.image, **copied,
        "claim": grafana.claim, "claim_uid": claim["metadata"]["uid"], "size": size,
        "volume": volume["metadata"]["name"], "reclaim_policy": volume["spec"]["persistentVolumeReclaimPolicy"],
        "snapshot": snapshot["metadata"]["name"], "snapshot_uid": snapshot["metadata"]["uid"],
        "snapshot_content": snapshot["status"]["boundVolumeSnapshotContentName"],
    }
    path = folder / f"grafana-backup-{attempt}.json"
    with path.open("x", encoding="utf-8") as file:
        json.dump(receipt, file, indent=2)
    say(json.dumps(receipt, indent=2))
    say(f"BACKED UP AND PROVED. Keep {path}. Grafana is stopped: sync now, then run start with the new image.")


def start(cluster: Cluster, image: str) -> None:
    grafana = Grafana(cluster)
    if grafana.image != image:
        raise Stop(f"the Deployment has {grafana.image}, not {image}. Sync the right version first")
    if grafana.replicas:
        raise Stop("Grafana is not stopped")
    require_free(cluster, grafana.claim)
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


def restore(cluster: Cluster, path: Path, new_claim: str | None) -> None:
    receipt = json.loads(path.read_text(encoding="utf-8"))
    grafana = Grafana(cluster)
    if not new_claim and (grafana.claim, cluster.get("pvc", grafana.claim)["metadata"]["uid"]) != (receipt["claim"], receipt["claim_uid"]):
        raise Stop("this receipt belongs to another claim")
    stop_grafana(cluster, grafana)
    if new_claim:
        snapshot = ready_snapshot(cluster.get("volumesnapshot", receipt["snapshot"]))
        found = snapshot and (snapshot["metadata"]["uid"], snapshot["status"]["boundVolumeSnapshotContentName"])
        if found != (receipt["snapshot_uid"], receipt["snapshot_content"]):
            raise Stop(f"snapshot {receipt['snapshot']} is not the recorded one")
        say(f"Making claim {new_claim} from {receipt['snapshot']} and checking it")
        claim_from_snapshot(cluster, receipt["snapshot"], new_claim, LASTING_CLASS, receipt["size"])
        on_volume(cluster, grafana, new_claim, "check", "grafana.db", receipt["sha256"])
        say(f"READY. The old volume was not touched. Grafana is stopped: set claimName in templates/grafana-deployment.yaml "
            f"to {new_claim}, sync the old version, then run start {receipt['image']}.")
        return
    say("Checking the backup and putting it back")
    done = on_volume(cluster, grafana, grafana.claim, "restore", receipt["file"], receipt["sha256"], secrets.token_hex(4))
    say(f"RESTORED. The replaced files are in {done['folder']}: {', '.join(done['kept']) or 'none'}. "
        f"Grafana is stopped: sync the old version, then run start {receipt['image']}.")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--context", required=True, help="kubectl context of the cluster")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("backup", help="stop Grafana, back up its database and prove the backup")
    commands.add_parser("start", help="start a stopped Grafana on one exact image").add_argument("image")
    back = commands.add_parser("restore", help="put a proved backup in place of the database")
    back.add_argument("receipt", type=Path)
    back.add_argument("--new-claim", help="leave a damaged volume alone and make this claim from the snapshot")
    args = parser.parse_args(argv)
    cluster = Cluster(args.context)
    try:
        if args.command == "backup":
            backup(cluster, Path.cwd())
        elif args.command == "start":
            start(cluster, args.image)
        else:
            restore(cluster, args.receipt, args.new_claim)
    except Stop as reason:
        for stop in (reason.__context__, reason):  # a failed step, and then a helper pod that would not go
            if isinstance(stop, Stop):
                print(f"STOPPED: {stop}", file=sys.stderr)
        print(ADVICE[args.command], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
