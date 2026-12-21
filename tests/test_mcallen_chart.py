"""Check Valley Table search modes and the pinned image contract."""

import subprocess
import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "helm/mcallen"
APPLICATION = ROOT / "argocd/applications/mcallen.yaml"
CHART_FILES = {
    ".helmignore",
    "Chart.yaml",
    "README.md",
    "values.yaml",
    "templates/_helpers.tpl",
    "templates/certificate.yaml",
    "templates/deployment.yaml",
    "templates/hours-writer.yaml",
    "templates/ingress.yaml",
    "templates/service.yaml",
}


def render(*args, template="deployment"):
    show = ["--show-only", f"templates/{template}.yaml"] if template else []
    return subprocess.run(
        ["helm", "template", "mcallen", str(CHART), "--namespace", "garz-ai", *show, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


class McAllenChartTests(unittest.TestCase):
    def pod_template(self, *args):
        result = render(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return YAML(typ="safe").load(result.stdout)["spec"]["template"]

    def test_search_modes_mount_only_the_required_keys_in_web(self):
        for semantic, jev in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(semantic=semantic, jev=jev):
                flags = f"semantic.enabled={semantic},jev.enabled={jev},drive.provider=disabled".lower()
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

    def test_only_the_selected_routing_key_is_available_without_search(self):
        cases = (
            ("google", "mcallen-google-isochrones", "VALLEY_TABLE_GOOGLE_ISOCHRONES_KEY_FILE"),
            ("amazon", "mcallen-amazon-location", "VALLEY_TABLE_AMAZON_LOCATION_KEY_FILE"),
        )
        for provider, secret, variable in cases:
            with self.subTest(provider=provider):
                flags = f"semantic.enabled=false,hours.enabled=false,drive.provider={provider}"
                pod = self.pod_template("--set", flags)["spec"]
                [web] = pod["containers"]
                self.assertFalse(pod.get("initContainers"))
                self.assertEqual(pod["securityContext"]["fsGroup"], 65532)
                self.assertFalse(pod["automountServiceAccountToken"])
                self.assertEqual(pod["volumes"], [{"name": "drive-key", "secret": {
                    "secretName": secret, "optional": True, "defaultMode": 0o440,
                    "items": [{"key": "api-key", "path": "api-key"}],
                }}])
                directory = "/var/run/secrets/valley-table-drive"
                self.assertEqual(web["volumeMounts"], [{
                    "name": "drive-key", "mountPath": directory, "readOnly": True,
                }])
                self.assertEqual([e for e in web["env"] if e["name"].startswith("VALLEY_TABLE_")], [
                    {"name": "VALLEY_TABLE_DRIVE_PROVIDER", "value": provider},
                    {"name": variable, "value": f"{directory}/api-key"},
                ])

    def test_invalid_provider_cannot_enable_routing(self):
        for name in ("unknown", "true", "false", ""):
            with self.subTest(name=name):
                result = render("--set", f"drive.provider={name}")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("drive.provider", result.stderr)

    def test_string_false_cannot_enable_jev(self):
        result = render("--set-string", "jev.enabled=false")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jev.enabled", result.stderr)

    def test_image_is_pinned_by_digest_and_pulled_with_the_registry_secret(self):
        values = YAML(typ="safe").load(CHART / "values.yaml")
        image = values["image"]
        self.assertRegex(image["digest"], r"^sha256:[0-9a-f]{64}$")
        # A placeholder renders but cannot be pulled, so it must never be committed.
        self.assertNotEqual(image["digest"], "sha256:" + "0" * 64)
        self.assertRegex(image["sourceRevision"], r"^[0-9a-f]{40}$")
        self.assertNotIn("tag", image)
        template = self.pod_template()
        pod = template["spec"]
        [web] = pod["containers"]
        self.assertEqual(web["image"], f"{image['repository']}@{image['digest']}")
        self.assertEqual(pod["imagePullSecrets"], [{"name": "regcred"}])
        self.assertEqual(
            template["metadata"]["annotations"],
            {"valley-table.garz.ai/source-revision": image["sourceRevision"]},
        )

    def test_render_fails_without_a_complete_digest_and_commit(self):
        cases = {
            "image.digest": ("", "sha256:abc", "latest", "sha256:" + "A" * 64, "0" * 64),
            "image.sourceRevision": ("", "496adc4", "main", "A" * 40),
        }
        for key, values in cases.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    result = render("--set-string", f"{key}={value}")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(key, result.stderr)

    def test_switching_providers_preserves_search_keys_and_hours(self):
        for provider in ("google", "amazon"):
            with self.subTest(provider=provider):
                pod = self.pod_template("--set", f"drive.provider={provider}")["spec"]
                self.check_web_pod(pod, provider)

    def check_web_pod(self, pod, provider):
        [web] = pod["containers"]
        self.assertEqual(
            web["command"],
            ["python3", "-I", "-B", "/app/server.py", "--root", "/app", "--port", "8080",
             "--hours-snapshot", "/var/run/valley-hours/guide.snapshot"],
        )
        self.assertEqual(
            {m["name"]: m["mountPath"] for m in web["volumeMounts"]},
            {
                "embeddings-key": "/var/run/secrets/valley-table",
                "jev-key": "/var/run/secrets/valley-table-jev",
                "drive-key": "/var/run/secrets/valley-table-drive",
                "hours": "/var/run/valley-hours",
            },
        )
        self.assertEqual([v["name"] for v in pod["volumes"]], ["embeddings-key", "jev-key", "drive-key", "hours"])
        env = {entry["name"]: entry["value"] for entry in web["env"]}
        self.assertEqual(env["VALLEY_TABLE_DRIVE_PROVIDER"], provider)
        self.assertIn("VALLEY_TABLE_OPENAI_KEY_FILE", env)
        self.assertIn("VALLEY_TABLE_TYPESAFE_KEY_FILE", env)
        self.assertIs(web["securityContext"]["readOnlyRootFilesystem"], True)
        self.assertEqual(web["securityContext"]["capabilities"], {"drop": ["ALL"]})
        self.assertEqual(pod["securityContext"]["runAsUser"], 65532)
        self.assertEqual(web["resources"]["limits"], {"cpu": "200m", "memory": "128Mi"})

    def test_a_pod_with_no_mounts_still_renders(self):
        pod = self.pod_template("--set", "semantic.enabled=false,hours.enabled=false,drive.provider=disabled")["spec"]
        self.assertNotIn("volumes", pod)
        self.assertNotIn("volumeMounts", pod["containers"][0])
        self.assertNotIn("fsGroup", pod["securityContext"])
        self.assertFalse(any(e["name"].startswith("VALLEY_TABLE_") for e in pod["containers"][0]["env"]))

    def test_no_site_files_come_back_into_the_chart(self):
        found = {
            path.relative_to(CHART).as_posix()
            for path in CHART.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts
        }
        self.assertEqual(found, CHART_FILES)
        result = render(template=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        kinds = [doc["kind"] for doc in YAML(typ="safe").load_all(result.stdout) if doc]
        self.assertNotIn("ConfigMap", kinds)

    def test_old_objects_are_pruned_after_the_new_pod_is_healthy(self):
        application = YAML(typ="safe").load(APPLICATION)
        self.assertIn("PruneLast=true", application["spec"]["syncPolicy"]["syncOptions"])


if __name__ == "__main__":
    unittest.main()
