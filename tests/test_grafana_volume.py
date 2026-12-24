"""Tests for scripts/grafana_volume.py and the file steps it runs in a pod.

The file steps run as they do in the pod, on real SQLite files. The operator's commands run against a stand-in cluster
whose claims are folders and whose helper pods run those same steps.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import resource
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


def file_step(folder: Path, *command: str, largest: int | None = None) -> tuple[int, dict]:
    """Run one step the way the pod does. `largest` makes writing past that size fail, as a full disk does."""
    limit = None if largest is None else lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (largest, largest))
    done = subprocess.run([sys.executable, "-IB", "-c", volume.POD_STEPS.read_text(encoding="utf-8"), *command],
                          cwd=folder, capture_output=True, text=True, preexec_fn=limit)
    return done.returncode, json.loads(done.stdout.splitlines()[-1]) if done.stdout else {"stopped": done.stderr}


class FileSteps(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.database = self.folder / "grafana.db"
        make_database(self.database)

    def refuses(self, reason: str, *command: str, **limits) -> None:
        """The step stops with this reason and leaves every file as it was."""
        before = files(self.folder)
        code, report = file_step(self.folder, *command, **limits)
        self.assertEqual(code, 1)
        self.assertIn(reason, report["stopped"])
        self.assertEqual(files(self.folder), before)

    def backed_up(self) -> dict:
        code, report = file_step(self.folder, "backup", "copy")
        self.assertEqual(code, 0, report)
        return report

    def test_a_backup_is_a_second_sound_file_with_the_same_bytes(self):
        report = self.backed_up()
        self.assertEqual(sorted(files(self.folder)), ["copy", "grafana.db"])
        self.assertEqual((self.folder / "copy").read_bytes(), self.database.read_bytes())
        self.assertEqual(report["bytes"], self.database.stat().st_size)

    def test_a_backup_refuses_what_it_cannot_trust(self):
        for name in ("grafana.db-journal", "grafana.db-wal"):
            with self.subTest(name):
                (self.folder / name).write_bytes(b"left open")
                self.refuses("did not close its database cleanly", "backup", "copy")
                (self.folder / name).rename(self.folder / ("put away " + name))
        (self.folder / "copy").write_bytes(b"an earlier backup")
        self.refuses("already exists", "backup", "copy")
        self.refuses("could not copy", "backup", "another", largest=8192)
        damage(self.database)
        self.refuses("integrity check", "backup", "another")

    def test_a_copy_needs_room_to_spare(self):
        spec = importlib.util.spec_from_file_location("grafana_volume_pod", volume.POD_STEPS)
        steps = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(steps)
        size = self.database.stat().st_size
        for free, enough in ((2 * size, True), (2 * size - 1, False)):
            with self.subTest(free=free), contextlib.chdir(self.folder), mock.patch.object(steps.shutil, "disk_usage", lambda _: mock.Mock(free=free)):
                if enough:
                    steps.copy("grafana.db", "roomy")
                else:
                    self.assertRaisesRegex(steps.Stop, "not enough free space", steps.copy, "grafana.db", "tight")
        self.assertEqual(sorted(files(self.folder)), ["grafana.db", "roomy"])

    def test_a_check_needs_both_the_checksum_and_a_sound_file(self):
        good = self.backed_up()["sha256"]
        self.assertEqual(file_step(self.folder, "check", "copy", good)[0], 0)
        self.refuses("recorded checksum", "check", "copy", "0" * 64)
        self.refuses("not on this volume", "check", "missing", good)
        damage(self.folder / "copy")
        (self.folder / "twin").write_bytes((self.folder / "copy").read_bytes())
        broken = subprocess.run(["sha256sum", "copy"], cwd=self.folder, capture_output=True, text=True, check=True).stdout.split()[0]
        self.refuses("integrity check", "check", "twin", broken)

    def test_a_restore_puts_the_backup_back_and_keeps_everything_else(self):
        good = self.backed_up()["sha256"]
        make_database(self.database, "after")
        updated = self.database.read_bytes()
        (self.folder / "grafana.db-journal").write_bytes(b"left open")
        code, report = file_step(self.folder, "restore", "copy", good, "one")
        self.assertEqual(code, 0, report)
        self.assertEqual(notes(self.database), ["before"])
        self.assertEqual((self.folder / "replaced-one/grafana.db").read_bytes(), updated)
        self.assertEqual((self.folder / "replaced-one/grafana.db-journal").read_bytes(), b"left open")
        self.assertEqual(sorted(files(self.folder)), ["copy", "grafana.db", "replaced-one/grafana.db", "replaced-one/grafana.db-journal"])
        # The database is a file of its own, so using it doesn't change the backup.
        make_database(self.database, "later")
        self.assertEqual(notes(self.folder / "copy"), ["before"])

    def test_a_failed_restore_leaves_the_database_where_it_was(self):
        good = self.backed_up()["sha256"]
        make_database(self.database, "after")
        self.refuses("not on this volume", "restore", "missing", good, "one")
        self.refuses("recorded checksum", "restore", "copy", "0" * 64, "one")
        self.refuses("could not copy", "restore", "copy", good, "one", largest=8192)
        damage(self.folder / "copy")
        self.refuses("recorded checksum", "restore", "copy", good, "one")
        self.assertEqual(notes(self.database), ["before", "after"])

    def test_a_swap_that_fails_keeps_both_databases(self):
        good = self.backed_up()["sha256"]
        make_database(self.database, "after")
        (self.folder / "replaced-one").mkdir()
        code, report = file_step(self.folder, "restore", "copy", good, "one")
        self.assertEqual(code, 1)
        self.assertIn("could not swap the database", report["stopped"])
        self.assertEqual(notes(self.database), ["before", "after"])
        self.assertEqual(notes(self.folder / "grafana.db.restoring-one"), ["before"])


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

    def sync(self, image: str) -> None:
        """What Argo does here: the new version arrives and the number of replicas stays."""
        self.grafana["template"]["spec"]["containers"][0]["image"] = image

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
            folder = self.root / doc["spec"]["volumes"][0]["persistentVolumeClaim"]["claimName"]
            done = subprocess.run([sys.executable, *box["command"][1:]], cwd=folder, capture_output=True, text=True)
            doc.update(status={"phase": "Failed" if done.returncode else "Succeeded"}, logs=done.stdout + done.stderr)
            if "helper hangs" in self.breaks:
                doc["status"]["phase"] = "Pending"
        self.objects[kind, name] = doc
        if f"{kind} replaced" in self.breaks:
            self.objects[kind, name] = {**doc, "metadata": {**doc["metadata"], "uid": "someone-else"}}
        return doc

    def assert_like_grafana(self, pod: dict) -> None:
        """A helper has Grafana's user, group and node pool, and only when Grafana is off the volume."""
        assert {"fsGroup": 472, "runAsNonRoot": True, "runAsUser": 472, "runAsGroup": 472}.items() <= pod["securityContext"].items()
        assert pod["nodeSelector"] == self.grafana["template"]["spec"]["nodeSelector"]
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

    def receipt(self, cluster: FakeCluster) -> Path:
        [path] = cluster.root.glob("grafana-backup-*.json")
        return path

    def test_an_update_and_a_rollback(self):
        cluster = self.cluster()
        code, said = self.call(cluster, "backup")
        self.assertEqual(code, 0, said)
        receipt = json.loads(self.receipt(cluster).read_text())
        for fact in (CLAIM, "volume-of-" + CLAIM, "Retain", receipt["snapshot"], "content-of-" + receipt["snapshot"], receipt["sha256"]):
            self.assertIn(fact, said)
        # Proved before anything is updated: Grafana is stopped, and only the snapshot is left of what it made.
        self.assertEqual(cluster.grafana["replicas"], 0)
        self.assertEqual([kind for kind, _ in cluster.objects if kind in ("pod", "volumesnapshot")], ["volumesnapshot"])
        self.assertEqual([name for kind, name in cluster.objects if kind == "pvc"], [CLAIM])

        cluster.sync(NEW)
        self.assertEqual(self.call(cluster, "start", OLD)[0], 1)
        self.assertEqual(self.call(cluster, "start", NEW)[0], 0)
        self.assertEqual(cluster.grafana["replicas"], 1)
        make_database(cluster.root / CLAIM / "grafana.db", "after")

        code, said = self.call(cluster, "restore", str(self.receipt(cluster)))
        self.assertEqual(code, 0, said)
        self.assertEqual((notes(cluster.root / CLAIM / "grafana.db"), cluster.grafana["replicas"]), (["before"], 0))
        self.assertEqual(self.call(cluster, "start", OLD)[0], 1)  # the old version isn't synced yet
        cluster.sync(OLD)
        self.assertEqual(self.call(cluster, "start", OLD)[0], 0)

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
        code, said = self.call(cluster, "backup")
        self.assertEqual(code, 0, said)
        image = deployment["spec"]["template"]["spec"]["containers"][0]["image"]
        self.assertEqual(self.call(cluster, "start", image)[0], 0)

    def test_every_attempt_has_names_of_its_own(self):
        cluster = self.cluster()
        for _ in range(2):
            self.assertEqual(self.call(cluster, "backup")[0], 0)
        self.assertEqual(len(cluster.made), len(set(cluster.made)))
        self.assertEqual(len(list((cluster.root / CLAIM).glob("grafana.db.backup-*"))), 2)

    def test_a_backup_that_is_not_proved_stops_before_the_update(self):
        for broken, reason, last in (
                ("bad snapshot", "recorded checksum", "pod"), ("snapshot never ready", "gave up waiting for snapshot", "volumesnapshot"),
                ("snapshot fails", "out of snapshots", "volumesnapshot"), ("volumesnapshot exists", "already exists", "volumesnapshot"),
                ("volumesnapshot replaced", "replaced by another object", "volumesnapshot"), ("pod exists", "already exists", "pod"),
                ("pvc exists", "already exists", "pvc"), ("pvc replaced", "replaced by another object", "pod"),
                ("helper hangs", "gave up waiting for pod", "pod"), ("pod stays", "timed out", "pod")):
            with self.subTest(broken):
                cluster = self.cluster(broken)
                before = (cluster.root / CLAIM / "grafana.db").read_bytes()
                code, said = self.call(cluster, "backup")
                self.assertEqual((code, cluster.made[-1][0]), (1, last), said)
                self.assertIn(reason, said)
                self.assertNotIn("PROVED", said)
                self.assertEqual(list(cluster.root.glob("grafana-backup-*.json")), [])
                self.assertEqual((cluster.root / CLAIM / "grafana.db").read_bytes(), before)

    def test_a_failed_proof_keeps_its_claim_to_look_at(self):
        cluster = self.cluster("bad snapshot")
        self.call(cluster, "backup")
        self.assertEqual(len([name for kind, name in cluster.objects if kind == "pvc"]), 2)

    def test_grafana_never_starts_beside_a_helper(self):
        cluster = self.cluster("helper hangs", "pod stays")
        code, said = self.call(cluster, "backup")
        self.assertEqual(code, 1)
        self.assertIn("gave up waiting for pod", said)  # both reasons: the step, and then the pod that stays
        self.assertIn("kubectl delete pod", said)
        code, said = self.call(cluster, "start", OLD)
        self.assertEqual((code, cluster.grafana["replicas"]), (1, 0))
        self.assertIn("must be gone first: grafana-volume-", said)

    def test_start_needs_a_stopped_grafana_and_waits_until_it_is_ready(self):
        cluster = self.cluster("grafana not ready")
        self.assertIn("not stopped", self.call(cluster, "start", OLD)[1])
        cluster.grafana["replicas"] = 0
        code, said = self.call(cluster, "start", OLD)
        self.assertEqual(code, 1)
        self.assertIn("gave up waiting for Grafana to be ready", said)
        # It may have changed the database by now, so the advice is not the one for a backup that failed.
        self.assertIn("roll back", said)
        self.assertNotIn("Nothing was updated", said)

    def test_a_rollback_refuses_a_backup_that_is_missing_changed_or_from_another_claim(self):
        for name in ("missing", "changed", "another claim"):
            with self.subTest(name):
                cluster = self.cluster()
                self.call(cluster, "backup")
                receipt = json.loads(self.receipt(cluster).read_text())
                copy = cluster.root / CLAIM / receipt["file"]
                if name == "missing":
                    copy.rename(copy.with_name("elsewhere"))
                elif name == "changed":
                    make_database(copy, "not what was backed up")
                else:
                    cluster.objects["pvc", CLAIM]["metadata"]["uid"] = "claim-2"
                make_database(cluster.root / CLAIM / "grafana.db", "after")
                before = files(cluster.root / CLAIM)
                code, said = self.call(cluster, "restore", str(self.receipt(cluster)))
                self.assertEqual(code, 1, said)
                self.assertNotIn("RESTORED", said)
                self.assertIn("Do not start Grafana until a restore has succeeded", said)
                self.assertEqual(files(cluster.root / CLAIM), before)

    def test_a_damaged_volume_is_left_alone_and_a_new_claim_is_made(self):
        cluster = self.cluster()
        self.call(cluster, "backup")
        damage(cluster.root / CLAIM / "grafana.db")
        before = files(cluster.root / CLAIM)
        code, said = self.call(cluster, "restore", str(self.receipt(cluster)), "--new-claim", "restored")
        self.assertEqual(code, 0, said)
        self.assertEqual(files(cluster.root / CLAIM), before)
        self.assertEqual(notes(cluster.root / "restored" / "grafana.db"), ["before"])
        self.assertEqual(cluster.objects["pvc", "restored"]["asked"]["storageClassName"], "do-block-storage-retain")

        snapshot = json.loads(self.receipt(cluster).read_text())["snapshot"]
        damage(cluster.root / snapshot / "grafana.db")
        code, said = self.call(cluster, "restore", str(self.receipt(cluster)), "--new-claim", "from a bad snapshot")
        self.assertEqual(code, 1)
        self.assertNotIn("READY", said)
        cluster.objects["volumesnapshot", snapshot]["metadata"]["uid"] = "someone-else"
        self.assertIn("not the recorded one", self.call(cluster, "restore", str(self.receipt(cluster)), "--new-claim", "again")[1])

    def test_the_helper_runs_the_image_the_chart_already_pins(self):
        image = YAML(typ="safe").load(ROOT / "helm/garz-observability/values.yaml")["sentryDiscord"]["image"]
        self.assertEqual(volume.HELPER_IMAGE, image["repository"] + "@" + image["digest"])


if __name__ == "__main__":
    unittest.main()
