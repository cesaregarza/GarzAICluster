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
    "templates/editions.yaml",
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

    def test_service_switch_changes_only_the_selector(self):
        lint = subprocess.run(["helm", "lint", str(CHART)], text=True, capture_output=True)
        self.assertEqual(lint.returncode, 0, lint.stdout + lint.stderr)
        configurations = []
        for serve in (False, True):
            result = render("--set", f"editions.serve={str(serve).lower()}", template=None)
            self.assertEqual(result.returncode, 0, result.stderr)
            docs = {(v["kind"], v["metadata"]["name"]): v
                    for v in YAML(typ="safe").load_all(result.stdout) if v}
            selector = docs["Service", "mcallen"]["spec"].pop("selector")
            routed = [name for (kind, name), doc in docs.items() if kind == "Deployment"
                      and selector.items() <= doc["spec"]["template"]["metadata"]["labels"].items()]
            self.assertEqual(routed, ["mcallen-editions" if serve else "mcallen"])
            configurations.append(docs)
        self.assertEqual(*configurations)
        self.assertNotEqual(render("--set-string", "editions.serve=false").returncode, 0)

    def test_web_reads_only_the_projection_and_keeps_its_provider_keys(self):
        result = render(template="editions")
        self.assertEqual(result.returncode, 0, result.stderr)
        template = YAML(typ="safe").load(result.stdout)["spec"]["template"]
        pod = template["spec"]
        web, reader = pod["containers"]
        self.assertFalse(pod["automountServiceAccountToken"])
        self.assertFalse(pod.get("initContainers"))
        self.assertEqual(pod["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
        self.assertEqual(pod["securityContext"]["runAsUser"], 65532)
        self.assertEqual(reader["securityContext"]["runAsUser"], 65531)
        self.assertEqual(pod["securityContext"]["fsGroup"], 65532)
        self.assertNotIn("app.kubernetes.io/instance", template["metadata"]["labels"])
        pins = YAML(typ="safe").load(CHART / "values.yaml")["editions"]
        annotation = template["metadata"]["annotations"]["valley-table.garz.ai/source-revision"]
        self.assertEqual(annotation, pins["image"]["sourceRevision"])
        for container, key in ((web, "image"), (reader, "reader")):
            self.assertEqual(container["image"], pins[key]["repository"] + "@" + pins[key]["digest"])
            self.assertRegex(container["image"], r"@sha256:[a-f0-9]{64}$")
            context = container["securityContext"]
            self.assertTrue(context["readOnlyRootFilesystem"])
            self.assertFalse(context["allowPrivilegeEscalation"])
            self.assertEqual(context["capabilities"]["drop"], ["ALL"])
            self.assertNotIn("envFrom", container)
        self.assertNotIn("env", reader)
        self.assertNotIn("ports", reader)
        self.assertEqual(web["command"][:4], ["python3", "-I", "-B", "-c"])
        wrapper = web["command"][4]
        compile(wrapper, "<web entrypoint>", "exec")
        self.assertIn("for port in (53, 443)", wrapper)
        self.assertLess(wrapper.index("errno.EACCES"), wrapper.index("os.execv"))
        self.assertEqual(web["command"][5:], ["/app/edition_server.py", "--editions", "/projection",
                                              "--host", "0.0.0.0", "--root", "/app", "--port", "8080",
                                              "--metrics-port", "9109"])
        self.assertEqual(web["readinessProbe"]["httpGet"]["path"], "/readyz")
        self.assertEqual(web["livenessProbe"]["httpGet"]["path"], "/healthz")
        env = {e["name"]: e["value"] for e in web["env"]}
        self.assertEqual(env["PUBLIC_URL"], "https://mcallen.garz.ai")
        self.assertEqual(env["ALLOWED_ORIGINS"], env["PUBLIC_URL"])
        self.assertEqual(env["TMPDIR"], "/tmp")
        mounts = {v["name"]: v for v in web["volumeMounts"]}
        expected = {"projection", "temporary", "embeddings-key", "jev-key", "drive-key"}
        if pins["conventionsSha256"]:
            expected.add("conventions")
        self.assertEqual(set(mounts), expected)
        self.assertTrue(mounts["projection"]["readOnly"])
        self.assertEqual(mounts["projection"]["mountPath"], "/projection")
        self.assertEqual(mounts["temporary"], {"name": "temporary", "mountPath": "/tmp"})
        self.assertEqual(reader["volumeMounts"], [
            {"name": "projection", "mountPath": "/projection"},
            {"name": "status", "mountPath": "/status"},
            {"name": "reader-key", "mountPath": "/run/secrets/editions", "readOnly": True},
        ])
        volumes = {v["name"]: v for v in pod["volumes"]}
        self.assertNotIn("hours", volumes)
        for name, size in (("projection", "32Mi"), ("temporary", "16Mi"), ("status", "1Mi")):
            self.assertEqual(volumes[name]["emptyDir"], {"medium": "Memory", "sizeLimit": size})
        self.assertEqual(volumes["reader-key"]["secret"], {
            "secretName": "mcallen-editions", "defaultMode": 0o440,
            "items": [{"key": k, "path": k} for k in ("reader", "ca.crt")],
        })

    def test_only_the_live_web_container_serves_metrics_and_only_inside_the_cluster(self):
        def pod(docs, name):
            return docs["Deployment", name]["spec"]["template"]

        docs = self.resources()
        live = pod(docs, "mcallen-editions")
        web, reader = live["spec"]["containers"]
        self.assertEqual({port["name"]: port["containerPort"] for port in web["ports"]}, {"http": 8080, "metrics": 9109})
        self.assertEqual({key: value for key, value in live["metadata"]["annotations"].items() if key.startswith("prometheus.io/")},
                         {"prometheus.io/scrape": "true", "prometheus.io/port": "9109", "prometheus.io/path": "/metrics"})
        for other in (reader, pod(docs, "mcallen"), *(doc for (kind, _), doc in docs.items() if kind != "Deployment")):
            self.assertNotIn("9109", str(other))
            self.assertNotIn("metrics", str(other))

        web["command"] = web["command"][:-2]
        web["ports"] = [port for port in web["ports"] if port["name"] != "metrics"]
        for key in ("scrape", "port", "path"):
            del live["metadata"]["annotations"]["prometheus.io/" + key]
        self.assertEqual(self.resources("--set", "editions.metricsPort="), docs)

    def resources(self, *args):
        result = render(*args, template=None)
        self.assertEqual(result.returncode, 0, result.stderr)
        return {(d["kind"], d["metadata"]["name"]): d
                for d in YAML(typ="safe").load_all(result.stdout) if d}

    def test_conventions_change_only_the_editions_web_mount_and_settings(self):
        settings = YAML(typ="safe").load(CHART / "values.yaml")["editions"]
        pin = settings["conventionsSha256"]
        evidence = settings.get("conventionsEvidenceSha256", "")
        if pin == "":
            disabled = self.resources()
            pin = "0123456789abcdef" * 4
            enabled = self.resources("--set-string", f"editions.conventionsSha256={pin}")
        else:
            self.assertRegex(pin, r"^[0-9a-f]{64}$")
            self.assertNotEqual(pin, "0" * 64)
            enabled = self.resources()
            disabled = self.resources("--set-string", "editions.conventionsSha256=")
        pod = enabled["Deployment", "mcallen-editions"]["spec"]["template"]["spec"]
        web, reader = pod["containers"]
        self.assertEqual((web["name"], reader["name"]), ("web", "reader"))
        directory = "/var/run/secrets/valley-table-conventions"
        web["env"].remove({"name": "VALLEY_TABLE_CONVENTIONS_FILE", "value": f"{directory}/rules.json"})
        web["env"].remove({"name": "VALLEY_TABLE_CONVENTIONS_SHA256", "value": pin})
        if evidence:
            self.assertRegex(evidence, r"^[0-9a-f]{64}$")
            self.assertNotEqual(evidence, "0" * 64)
            web["env"].remove({"name": "VALLEY_TABLE_CONVENTIONS_EVIDENCE_SHA256", "value": evidence})
        web["volumeMounts"].remove({"name": "conventions", "mountPath": directory, "readOnly": True})
        pod["volumes"].remove({"name": "conventions", "secret": {
            "secretName": f"mcallen-conventions-{pin[:16]}", "defaultMode": 0o440,
            "items": [{"key": "rules.json", "path": "rules.json"}],
        }})
        self.assertNotIn("conventions", str(disabled).lower())
        self.assertEqual(enabled, disabled)

    def test_evidence_adds_only_one_web_setting_and_requires_the_rules_pin(self):
        def release(rules, proof):
            return self.resources("--set-string", f"editions.conventionsSha256={rules}",
                                  "--set-string", f"editions.conventionsEvidenceSha256={proof}")

        rules, proof = "ab" * 32, "cd" * 32
        exact, current = release(rules, ""), release(rules, proof)
        variable = "VALLEY_TABLE_CONVENTIONS_EVIDENCE_SHA256"
        self.assertNotIn(variable, str(exact))
        absent = self.resources("--set-string", f"editions.conventionsSha256={rules}",
                                "--set", "editions.conventionsEvidenceSha256=null")
        self.assertEqual(absent, exact)
        web, _ = current["Deployment", "mcallen-editions"]["spec"]["template"]["spec"]["containers"]
        web["env"].remove({"name": variable, "value": proof})
        self.assertEqual(current, exact)
        withdrawn = release("", proof)
        self.assertNotIn("conventions", str(withdrawn).lower())
        self.assertEqual(withdrawn, release("", ""))

    def test_conventions_reject_invalid_pins(self):
        for key in ("editions.conventionsSha256", "editions.conventionsEvidenceSha256"):
            for value in ("abc", "A" * 64, "a" * 65, "sha256:" + "a" * 64, "false"):
                with self.subTest(key=key, value=value):
                    result = render("--set", f"{key}={value}", template="editions")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(key, result.stderr)

    def test_only_public_paths_reach_the_service(self):
        result = render(template="ingress")
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = YAML(typ="safe").load(result.stdout)["spec"]["rules"][0]["http"]["paths"]
        exact = {"/", "/privacy", "/terms", "/mcp", "/healthz", "/app.js", "/list.js", "/style.css",
                 "/base.css", "/place.css", "/favicon.svg", "/geist.woff2", "/geist-vietnamese.woff2",
                 "/geist-mono.woff2", "/share.png", "/apple-touch-icon.png", "/sitemap.xml"}
        expected = {path: "Exact" for path in exact}
        expected.update({path: "Prefix" for path in ("/api", "/assets", "/place")})
        self.assertEqual({p["path"]: p["pathType"] for p in paths}, expected)
        self.assertTrue(all(p["backend"]["service"]["name"] == "mcallen" for p in paths))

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
        self.assertNotIn("Secret", kinds)

    def test_old_objects_are_pruned_after_the_new_pod_is_healthy(self):
        application = YAML(typ="safe").load(APPLICATION)
        self.assertIn("PruneLast=true", application["spec"]["syncPolicy"]["syncOptions"])


if __name__ == "__main__":
    unittest.main()
