"""Render the web Deployment with each Valley Table search mode."""

import subprocess
import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]


def render(*args):
    return subprocess.run(
        [
            "helm", "template", "mcallen", "helm/mcallen", "--namespace", "garz-ai",
            "--show-only", "templates/deployment.yaml", *args,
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
                # Kubernetes interprets 0440 as octal in a YAML 1.1 document.
                deployment = YAML(typ="safe").load("%YAML 1.1\n" + result.stdout)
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
