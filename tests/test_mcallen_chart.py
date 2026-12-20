"""Check Valley Table search modes and the promoted runtime file contract."""

import base64
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/mcallen"
VOCABULARY = ("vocabulary.json", "vocabulary.py")


def render(*args, chart=CHART, template="deployment"):
    return subprocess.run(
        [
            "helm", "template", "mcallen", str(chart), "--namespace", "garz-ai",
            "--show-only", f"templates/{template}.yaml", *args,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


class McAllenChartTests(unittest.TestCase):
    def test_search_modes_mount_only_the_required_keys_in_web(self):
        for semantic, jev in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(semantic=semantic, jev=jev):
                flags = f"semantic.enabled={semantic},jev.enabled={jev}".lower()
                result = render("--set", flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                deployment = YAML(typ="safe").load(result.stdout)
                pod = deployment["spec"]["template"]["spec"]
                self.assertFalse(pod.get("initContainers"))
                [web] = pod["containers"]
                self.assertEqual(web["name"], "web")
                self.assertNotIn("envFrom", web)
                self.assertFalse(any("valueFrom" in item for item in web["env"]))
                self.assertIs(pod["automountServiceAccountToken"], False)
                secrets = {v["name"]: v["secret"] for v in pod["volumes"] if "secret" in v}
                mounts = {v["name"]: v for v in web["volumeMounts"]}
                env = {v["name"]: v for v in web["env"]}

                expected = set()
                if semantic:
                    expected.add("embeddings-key")
                    self.assertEqual(secrets["embeddings-key"]["secretName"], "mcallen-embeddings")
                    self.assertEqual(pod["securityContext"]["fsGroup"], 65532)
                self.assertEqual("VALLEY_TABLE_OPENAI_KEY_FILE" in env, semantic)
                self.assertEqual("embeddings-key" in mounts, semantic)
                if semantic and jev:
                    expected.add("jev-key")
                    self.assertEqual(secrets["jev-key"], {
                        "secretName": "mcallen-jev",
                        "optional": True,
                        "defaultMode": 0o440,
                        "items": [{"key": "api-key", "path": "api-key"}],
                    })
                    directory = "/var/run/secrets/valley-table-jev"
                    self.assertEqual(mounts["jev-key"], {
                        "name": "jev-key", "mountPath": directory, "readOnly": True,
                    })
                    self.assertEqual(env["VALLEY_TABLE_TYPESAFE_KEY_FILE"], {
                        "name": "VALLEY_TABLE_TYPESAFE_KEY_FILE", "value": f"{directory}/api-key",
                    })
                else:
                    self.assertNotIn("jev-key", mounts)
                    self.assertNotIn("VALLEY_TABLE_TYPESAFE_KEY_FILE", env)
                self.assertEqual(set(secrets), expected)

    def test_string_false_cannot_enable_jev(self):
        result = render("--set-string", "jev.enabled=false")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jev.enabled", result.stderr)

    def test_old_objects_are_pruned_after_the_new_pod_is_healthy(self):
        application = YAML(typ="safe").load(ROOT / "argocd/applications/mcallen.yaml")
        self.assertIn("PruneLast=true", application["spec"]["syncPolicy"]["syncOptions"])

    def test_app_configmap_ships_every_mandatory_runtime_file(self):
        promote = runpy.run_path(str(CHART / "promote.py"))
        mandatory = {
            path.removeprefix("site/")
            for path in promote["ALLOWED"]
            if path.startswith("site/")
        }
        self.assertLessEqual(set(VOCABULARY), mandatory)

        result = render(template="configmap")
        self.assertEqual(result.returncode, 0, result.stderr)
        configmaps = [doc for doc in YAML(typ="safe").load_all(result.stdout) if doc]
        [app] = [doc for doc in configmaps if doc["metadata"]["name"].endswith("-app")]
        # data.json is mandatory too, but ships in its own ConfigMap.
        self.assertEqual(set(app["binaryData"]), mandatory - {"data.json"})
        for name, encoded in app["binaryData"].items():
            with self.subTest(name=name):
                self.assertEqual(
                    base64.b64decode(encoded), (CHART / "site" / name).read_bytes()
                )

    def test_render_fails_without_a_vocabulary_file(self):
        for name in VOCABULARY:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                chart = Path(tmp) / "mcallen"
                shutil.copytree(CHART, chart)
                (chart / "site" / name).unlink()
                result = render(chart=chart, template="configmap")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"site/{name} is missing or empty", result.stderr)
