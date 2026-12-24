"""Tests for scripts/grafana_volume.py and the check it runs in a pod.

The check runs as it does in the pod, on real SQLite files. The operator's commands run against a stand-in cluster whose
claims are folders and whose helper pods run that same check.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("grafana_volume", ROOT / "scripts" / "grafana_volume.py")
volume = importlib.util.module_from_spec(spec)
spec.loader.exec_module(volume)

OLD, NEW = "grafana/grafana:10.4.3", "grafana/grafana:12.4.18"
CLAIM = "splattop-prod-grafana-storage"


def make_database(path: Path, note: str = "before") -> None:
    with contextlib.closing(sqlite3.connect(path)) as database:
        database.execute("CREATE TABLE IF NOT EXISTS note (text)")
        database.execute("CREATE TABLE IF NOT EXISTS filler (n INTEGER PRIMARY KEY, text)")
        database.execute("INSERT INTO note VALUES (?)", (note,))
        database.executemany("INSERT INTO filler (text) VALUES (?)", [("made up " * 40,)] * 400)
        database.execute("CREATE INDEX IF NOT EXISTS by_text ON filler (text, n)")
        database.commit()


def notes(path: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(path)) as database:
        return [text for text, in database.execute("SELECT text FROM note")]


def damage(path: Path) -> None:
    """Break a page in the middle. The file keeps its size and still opens."""
    data = bytearray(path.read_bytes())
    middle = len(data) // 2
    data[middle:middle + 4096] = b"\x5a" * 4096
    path.write_bytes(data)


def files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def pod_check(folder: Path, *expected: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-IB", "-c", volume.POD_CHECK.read_text(encoding="utf-8"), *expected],
                          cwd=folder, capture_output=True, text=True)


class PodCheck(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / "grafana.db"
        make_database(self.database)
        self.sha256 = hashlib.sha256(self.database.read_bytes()).hexdigest()

    def refuses(self, reason: str, *expected: str) -> None:
        done = pod_check(self.folder, *expected)
        self.assertEqual(done.returncode, 1)
        self.assertIn(reason, json.loads(done.stdout)["stopped"])

    def test_a_whole_database_is_reported_and_left_alone(self):
        before = files(self.folder)
        report = {"sha256": self.sha256, "bytes": self.database.stat().st_size}
        for expected in ((), (self.sha256,)):
            self.assertEqual(json.loads(pod_check(self.folder, *expected).stdout), report)
        self.assertEqual(files(self.folder), before)

    def test_another_or_a_missing_database_is_refused(self):
        make_database(self.database, "after")
        self.refuses("not the file in the receipt", self.sha256)
        self.database.rename(self.folder / "elsewhere")
        self.refuses("there is no grafana.db", self.sha256)

    def test_a_damaged_database_is_refused_even_when_its_checksum_is_the_one_expected(self):
        def refused():
            self.refuses("integrity check")
            self.refuses("integrity check", hashlib.sha256(self.database.read_bytes()).hexdigest())

        with contextlib.closing(sqlite3.connect(self.database)) as database:  # SQLite can read this, but the index is wrong
            database.execute("PRAGMA writable_schema=ON")
            database.execute("UPDATE sqlite_master SET sql = 'CREATE INDEX by_text ON filler (n, text)' WHERE name = 'by_text'")
            database.commit()
        refused()
        damage(self.database)  # and this it can't read at all
        refused()

    def test_a_journal_beside_the_right_database_is_refused(self):
        for name in ("grafana.db-journal", "grafana.db-shm"):
            (self.folder / name).write_bytes(b"left open")
            self.refuses("did not close its database cleanly, it left " + name, self.sha256)
            (self.folder / name).rename(self.folder / ("put away " + name))

    def test_changes_that_are_only_in_the_wal_are_refused(self):
        with contextlib.closing(sqlite3.connect(self.database)) as database:
            database.execute("PRAGMA journal_mode=WAL")
        sha256 = hashlib.sha256(self.database.read_bytes()).hexdigest()
        self.assertEqual(pod_check(self.folder, sha256).returncode, 0)
        with contextlib.closing(sqlite3.connect(self.database)) as database:
            database.execute("INSERT INTO note VALUES ('after')")
            database.commit()
            self.assertEqual(hashlib.sha256(self.database.read_bytes()).hexdigest(), sha256)  # the file itself hasn't changed
            self.refuses("it left grafana.db-wal", sha256)


class FakeCluster(volume.Cluster):
    """kubectl over folders: one per claim. `breaks` names what goes wrong."""

    def __init__(self, root: Path, *breaks: str):
        super().__init__("made-up")
        self.root, self.breaks, self.made, self.count = root, set(breaks), [], 0
        (root / CLAIM).mkdir()
        make_database(root / CLAIM / "grafana.db")
        security = {"fsGroup": 472, "runAsNonRoot": True}
        container = {"image": OLD, "securityContext": {"runAsUser": 472, "runAsGroup": 472}}
        self.objects = {
            ("deployment", volume.DEPLOYMENT): {"spec": {
                "replicas": 1, "selector": {"matchLabels": {"component": "grafana"}},
                "template": {"spec": {"securityContext": security, "nodeSelector": {"pool": "made-up"}, "containers": [container],
                                      "volumes": [{"name": "tmp"}, {"persistentVolumeClaim": {"claimName": CLAIM}}]}}}},
            ("pvc", CLAIM): self.claim(CLAIM, "claim-1"),
            ("pv", "volume-of-" + CLAIM): {"metadata": {"name": "volume-of-" + CLAIM}, "spec": {
                "claimRef": {"uid": "claim-1"}, "persistentVolumeReclaimPolicy": "Retain"}},
        }

    @staticmethod
    def claim(name: str, uid: str) -> dict:
        return {"metadata": {"name": name, "uid": uid}, "spec": {"volumeName": "volume-of-" + name, "storageClassName": "do-block-storage"},
                "status": {"phase": "Bound", "capacity": {"storage": "5Gi"}}}

    @property
    def grafana(self) -> dict:
        return self.objects["deployment", volume.DEPLOYMENT]["spec"]

    def sync(self, image: str, claim: str = CLAIM) -> None:
        """What Argo does here: the new version and claim arrive, and the number of replicas stays."""
        pod = self.grafana["template"]["spec"]
        pod["containers"][0]["image"] = image
        pod["volumes"] = [{"name": "tmp"}, {"persistentVolumeClaim": {"claimName": claim}}]

    def run(self, *args: str, stdin: str | None = None) -> str:
        verb, kind = args[0], args[1].split("/")[0]
        if verb == "create":
            return json.dumps(self.make(json.loads(stdin)))
        if verb == "scale":
            self.grafana["replicas"] = int(args[2].split("=")[1])
            return ""
        if verb == "logs":
            return self.objects["pod", args[1]]["logs"]
        if verb == "delete":
            if f"{kind} stays" in self.breaks:
                raise volume.Stop(f"kubectl delete {kind} {args[2]}: timed out")
            del self.objects[kind, args[2]]
            return ""
        if kind == "pods":
            pods = [item for (name, _), item in self.objects.items() if name == "pod"]
            return json.dumps({"items": pods + ([self.grafana_pod()] if self.grafana["replicas"] else [])})
        return json.dumps(self.objects[kind, args[2]])

    def grafana_pod(self) -> dict:
        image = self.grafana["template"]["spec"]["containers"][0]["image"]
        ready = "False" if "grafana not ready" in self.breaks else "True"
        return {"metadata": {"name": "grafana-1", "labels": self.grafana["selector"]["matchLabels"]}, "spec": self.grafana["template"]["spec"],
                "status": {"conditions": [{"type": "Ready", "status": ready}], "containerStatuses": [{"imageID": image, "restartCount": 0}]}}

    def make(self, doc: dict) -> dict:
        kind = {"Pod": "pod", "VolumeSnapshot": "volumesnapshot", "PersistentVolumeClaim": "pvc"}[doc["kind"]]
        name = doc["metadata"]["name"]
        self.made.append((kind, name))
        if kind == "pod" and "the operator is cut off" in self.breaks:
            raise KeyboardInterrupt
        if f"{kind} exists" in self.breaks or (kind, name) in self.objects:
            raise volume.Stop(f'kubectl create: "{name}" already exists')
        self.count += 1
        doc["metadata"]["uid"] = uid = f"{kind}-{self.count}"
        if kind == "volumesnapshot":
            source = doc["spec"]["source"]["persistentVolumeClaimName"]
            shutil.copytree(self.root / source, self.root / name)
            if "bad snapshot" in self.breaks:
                damage(self.root / name / "grafana.db")
            doc["status"] = {"readyToUse": "snapshot never ready" not in self.breaks, "boundVolumeSnapshotContentName": "content-of-" + name}
            if "snapshot fails" in self.breaks:
                doc["status"] = {"error": {"message": "out of snapshots"}}
        elif kind == "pvc":
            shutil.copytree(self.root / doc["spec"]["dataSource"]["name"], self.root / name)
            doc.update(self.claim(name, uid), asked=doc["spec"])
        else:
            self.assert_like_grafana(doc["spec"])
            box = doc["spec"]["containers"][0]
            done = pod_check(self.root / doc["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"], *box["command"][4:])
            doc.update(status={"phase": "Failed" if done.returncode else "Succeeded"}, logs=done.stdout + done.stderr)
            if "helper hangs" in self.breaks:
                doc["status"]["phase"] = "Pending"
        self.objects[kind, name] = doc
        if f"{kind} replaced" in self.breaks:
            self.objects[kind, name] = {**doc, "metadata": {**doc["metadata"], "uid": "someone-else"}}
        return doc

    def assert_like_grafana(self, pod: dict) -> None:
        """A helper has Grafana's user, group and node pool, can't write, and only runs while Grafana is off."""
        assert {"fsGroup": 472, "runAsNonRoot": True, "runAsUser": 472, "runAsGroup": 472}.items() <= pod["securityContext"].items()
        assert pod["nodeSelector"] == self.grafana["template"]["spec"]["nodeSelector"]
        assert pod["containers"][0]["volumeMounts"][0]["readOnly"] is True
        assert self.grafana["replicas"] == 0


class Commands(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("PATIENCE", "PAUSE"):
            patch = mock.patch.object(volume, name, 0)
            patch.start()
            self.addCleanup(patch.stop)

    def cluster(self, *breaks: str) -> FakeCluster:
        root = self.root / f"cluster-{len(list(self.root.iterdir()))}"
        root.mkdir()
        return FakeCluster(root, *breaks)

    def call(self, cluster: FakeCluster, *args: str) -> tuple[int, str]:
        """Run one command as the operator would. Returns its exit code and everything it printed."""
        said = io.StringIO()
        with mock.patch.object(volume, "Cluster", lambda context: cluster), mock.patch.object(volume.Path, "cwd", lambda: cluster.root), \
                contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            code = volume.main(["--context", "made-up", *args])
        return code, said.getvalue()

    def works(self, cluster: FakeCluster, *args: str) -> str:
        code, said = self.call(cluster, *args)
        self.assertEqual(code, 0, said)
        return said

    def stays_stopped(self, cluster: FakeCluster, reason: str, *args: str) -> None:
        """The command stops for this reason and Grafana is not running afterwards."""
        code, said = self.call(cluster, *args)
        self.assertEqual((code, cluster.grafana["replicas"]), (1, 0), said)
        self.assertIn("STOPPED: ", said)
        self.assertIn(reason, said)

    def backed_up(self, cluster: FakeCluster) -> str:
        """Back up, and return the receipt's path."""
        self.works(cluster, "backup")
        [path] = cluster.root.glob("grafana-backup-*.json")
        return str(path)

    def updated(self, cluster: FakeCluster) -> str:
        """Back up, update, and let the new version change the database. Returns the receipt's path."""
        receipt = self.backed_up(cluster)
        cluster.sync(NEW)
        self.works(cluster, "start", receipt, NEW)
        make_database(cluster.root / CLAIM / "grafana.db", "after")
        return receipt

    def test_an_update_and_a_rollback(self):
        cluster = self.cluster()
        said = self.works(cluster, "backup")
        [path] = cluster.root.glob("grafana-backup-*.json")
        receipt = json.loads(path.read_text())
        for fact in (CLAIM, "volume-of-" + CLAIM, "Retain", receipt["snapshot"], "content-of-" + receipt["snapshot"], receipt["sha256"]):
            self.assertIn(fact, said)
        # Proved before anything is updated: Grafana is stopped, and only the snapshot is left of what it made.
        self.assertEqual(cluster.grafana["replicas"], 0)
        self.assertEqual([kind for kind, _ in cluster.objects if kind in ("pod", "volumesnapshot")], ["volumesnapshot"])
        self.assertEqual([name for kind, name in cluster.objects if kind == "pvc"], [CLAIM])

        self.stays_stopped(cluster, "Sync the right version first", "start", str(path), NEW)
        cluster.sync(NEW)
        self.works(cluster, "start", str(path), NEW)
        self.assertEqual(cluster.grafana["replicas"], 1)
        make_database(cluster.root / CLAIM / "grafana.db", "after")
        updated = files(cluster.root / CLAIM)

        self.works(cluster, "restore", str(path), "--new-claim", "restored")
        self.assertEqual(cluster.grafana["replicas"], 0)
        self.assertEqual(cluster.objects["pvc", "restored"]["asked"]["storageClassName"], "do-block-storage-retain")
        cluster.sync(OLD, "restored")
        self.works(cluster, "start", str(path), OLD)
        self.assertEqual(cluster.grafana["replicas"], 1)
        self.assertEqual(notes(cluster.root / "restored" / "grafana.db"), ["before"])
        self.assertEqual(files(cluster.root / CLAIM), updated)

    def test_giving_up_before_the_sync(self):
        cluster = self.cluster()
        self.works(cluster, "start", self.backed_up(cluster), OLD)
        self.assertEqual(cluster.grafana["replicas"], 1)

    def test_the_old_version_never_starts_on_a_database_the_new_one_changed(self):
        cluster = self.cluster()
        receipt = self.updated(cluster)
        cluster.grafana["replicas"] = 0
        cluster.sync(OLD)
        self.stays_stopped(cluster, "not the file in the receipt", "start", receipt, OLD)

    def test_a_restore_that_was_cut_off_starts_nothing_and_can_be_done_again(self):
        cluster = self.cluster()
        receipt = self.updated(cluster)
        cluster.breaks = {"the operator is cut off"}
        with self.assertRaises(KeyboardInterrupt):
            self.call(cluster, "restore", receipt, "--new-claim", "unproved")
        cluster.breaks = set()
        self.assertIn(("pvc", "unproved"), cluster.objects)
        cluster.sync(OLD)
        self.stays_stopped(cluster, "not the file in the receipt", "start", receipt, OLD)

        self.stays_stopped(cluster, "already exists", "restore", receipt, "--new-claim", "unproved")
        self.works(cluster, "restore", receipt, "--new-claim", "second")
        cluster.sync(OLD, "second")
        self.works(cluster, "start", receipt, OLD)

    def test_a_new_claim_with_another_database_is_never_started(self):
        cluster = self.cluster()
        receipt = self.updated(cluster)
        damage(cluster.root / json.loads(Path(receipt).read_text())["snapshot"] / "grafana.db")
        self.stays_stopped(cluster, "not the file in the receipt", "restore", receipt, "--new-claim", "wrong")
        cluster.sync(OLD, "wrong")
        self.stays_stopped(cluster, "not the file in the receipt", "start", receipt, OLD)

    def test_only_the_recorded_snapshot_is_restored(self):
        cluster = self.cluster()
        receipt = self.updated(cluster)
        cluster.objects["volumesnapshot", json.loads(Path(receipt).read_text())["snapshot"]]["metadata"]["uid"] = "someone-else"
        code, said = self.call(cluster, "restore", receipt, "--new-claim", "restored")
        self.assertEqual(code, 1)
        self.assertIn("not the recorded one", said)
        self.assertNotIn(("pvc", "restored"), cluster.objects)

    def test_every_attempt_has_names_of_its_own(self):
        cluster = self.cluster()
        for _ in range(2):
            self.works(cluster, "backup")
        self.assertEqual(len(cluster.made), len(set(cluster.made)))
        self.assertEqual(len(list(cluster.root.glob("grafana-backup-*.json"))), 2)

    def test_a_backup_that_is_not_proved_leaves_no_receipt(self):
        for broken, reason, last in (
                ("bad snapshot", "not the file in the receipt", "pod"), ("snapshot never ready", "gave up waiting for snapshot", "volumesnapshot"),
                ("snapshot fails", "out of snapshots", "volumesnapshot"), ("volumesnapshot exists", "already exists", "volumesnapshot"),
                ("volumesnapshot replaced", "replaced by another object", "volumesnapshot"), ("pod exists", "already exists", "pod"),
                ("pvc exists", "already exists", "pvc"), ("pvc replaced", "replaced by another object", "pod"),
                ("helper hangs", "gave up waiting for pod", "pod"), ("pod stays", "timed out", "pod")):
            with self.subTest(broken):
                cluster = self.cluster(broken)
                before = files(cluster.root / CLAIM)
                self.stays_stopped(cluster, reason, "backup")
                self.assertEqual(cluster.made[-1][0], last)
                self.assertEqual(list(cluster.root.glob("grafana-backup-*.json")), [])
                self.assertEqual(files(cluster.root / CLAIM), before)

    def test_a_backup_that_stops_says_how_to_bring_grafana_back(self):
        self.stays_stopped(self.cluster("bad snapshot"), "kubectl --context made-up -n monitoring scale deployment/splattop-prod-grafana --replicas=1", "backup")

    def test_a_failed_proof_keeps_its_claim_to_look_at(self):
        cluster = self.cluster("bad snapshot")
        self.call(cluster, "backup")
        self.assertEqual(len([name for kind, name in cluster.objects if kind == "pvc"]), 2)

    def test_grafana_never_starts_beside_a_helper(self):
        cluster = self.cluster()
        receipt = self.backed_up(cluster)
        cluster.breaks = {"helper hangs", "pod stays"}
        code, said = self.call(cluster, "start", receipt, OLD)
        self.assertEqual((code, cluster.grafana["replicas"]), (1, 0))
        self.assertIn("gave up waiting for pod", said)  # both reasons: the check, and then the pod that stays
        self.assertIn("kubectl delete pod", said)
        cluster.breaks = set()
        self.stays_stopped(cluster, "must be gone first: grafana-volume-", "start", receipt, OLD)

    def test_start_needs_a_stopped_grafana_and_waits_until_it_is_ready(self):
        cluster = self.cluster("grafana not ready")
        receipt = self.backed_up(cluster)
        code, said = self.call(cluster, "start", receipt, OLD)
        self.assertEqual(code, 1)
        self.assertIn("gave up waiting for Grafana to be ready", said)
        self.assertIn("not stopped", self.call(cluster, "start", receipt, OLD)[1])

    @unittest.skipUnless(shutil.which("helm"), "helm is required")
    def test_it_reads_the_deployment_the_chart_renders(self):
        chart = ROOT / "helm/garz-observability"
        rendered = subprocess.run(["helm", "template", "garz-observability", str(chart), "--namespace", volume.NAMESPACE,
                                   "-f", str(chart / "values-prod.yaml"), "--show-only", "templates/grafana-deployment.yaml"],
                                  capture_output=True, text=True, check=True).stdout
        deployment = YAML(typ="safe").load(rendered)
        self.assertEqual(deployment["metadata"]["name"], volume.DEPLOYMENT)
        cluster = self.cluster()
        cluster.objects["deployment", volume.DEPLOYMENT] = deployment
        image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        self.works(cluster, "start", self.backed_up(cluster), image)

    def test_the_helper_runs_the_image_the_chart_already_pins(self):
        image = YAML(typ="safe").load(ROOT / "helm/garz-observability/values.yaml")["sentryDiscord"]["image"]
        self.assertEqual(volume.HELPER_IMAGE, image["repository"] + "@" + image["digest"])


if __name__ == "__main__":
    unittest.main()
