from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from ruamel.yaml import YAML

CHART = Path(__file__).resolve().parents[1] / "helm" / "garz-observability"
# Panels the Grafana image brings itself. Any other type needs a plugin.
BUILT_IN_PANELS = {
    "barchart", "bargauge", "gauge", "heatmap", "histogram", "logs", "piechart", "row", "stat",
    "state-timeline", "status-history", "table", "text", "timeseries",
}


@unittest.skipUnless(shutil.which("helm"), "helm is required")
class GrafanaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        output = subprocess.run(
            ["helm", "template", "garz-observability", str(CHART), "--namespace", "monitoring",
             "-f", str(CHART / "values-prod.yaml")],
            check=True, capture_output=True, text=True,
        ).stdout
        cls.documents = [doc for doc in YAML(typ="safe").load_all(output) if doc]

    def named(self, kind: str, name: str) -> dict:
        matches = [doc for doc in self.documents if doc["kind"] == kind and doc["metadata"]["name"] == name]
        self.assertEqual(len(matches), 1, name)
        return matches[0]

    def pod(self) -> dict:
        return self.named("Deployment", "splattop-prod-grafana")["spec"]["template"]["spec"]

    def settings(self) -> dict[str, str | None]:
        return {env["name"]: env.get("value") for env in self.pod()["containers"][0]["env"]}

    def dashboards(self) -> list[dict]:
        boards = []
        for volume in self.pod()["volumes"]:
            if volume["name"].startswith("grafana-dashboard-") and volume["name"] != "grafana-dashboard-providers":
                data = self.named("ConfigMap", volume["configMap"]["name"])["data"]
                keys = [item["key"] for item in volume["configMap"].get("items", [])] or data  # a folder is mounted whole
                boards += [json.loads(data[key]) for key in keys]
        return boards

    def test_a_login_is_required(self) -> None:
        settings = self.settings()
        self.assertEqual(settings["GF_AUTH_ANONYMOUS_ENABLED"], "false")
        self.assertEqual(settings["GF_PUBLIC_DASHBOARDS_ENABLED"], "false")

    def test_the_old_address_leads_to_the_new_one(self) -> None:
        settings = self.settings()
        self.assertEqual(settings["GF_SERVER_DOMAIN"], "grafana.garz.ai")
        self.assertEqual(settings["GF_SERVER_ROOT_URL"], "https://grafana.garz.ai/")
        self.assertEqual(settings["GF_SERVER_ENFORCE_DOMAIN"], "true")  # this is what sends other hosts there
        spec = self.named("Ingress", "grafana-ingress")["spec"]
        routes = {rule["host"]: rule["http"]["paths"] for rule in spec["rules"]}
        self.assertEqual(set(routes), {"grafana.garz.ai", "grafana.splat.top"})
        self.assertEqual(routes["grafana.garz.ai"], routes["grafana.splat.top"])

    def test_each_address_has_its_own_certificate(self) -> None:
        spec = self.named("Ingress", "grafana-ingress")["spec"]
        self.assertEqual({entry["secretName"]: entry["hosts"] for entry in spec["tls"]},
                         {"grafana-garz-ai-tls": ["grafana.garz.ai"], "grafana-tls": ["grafana.splat.top"]})

    def test_the_metrics_page_is_closed_from_outside(self) -> None:
        hosts = [rule["host"] for rule in self.named("Ingress", "grafana-ingress")["spec"]["rules"]]
        closed = self.named("Ingress", "grafana-ingress-metrics")
        self.assertEqual(closed["metadata"]["annotations"]["nginx.ingress.kubernetes.io/permanent-redirect"],
                         "https://grafana.garz.ai/login")
        self.assertEqual([rule["host"] for rule in closed["spec"]["rules"]], hosts)
        for rule in closed["spec"]["rules"]:
            self.assertEqual([(path["path"], path["pathType"]) for path in rule["http"]["paths"]], [("/metrics", "Prefix")])

    def test_nothing_is_downloaded_at_startup(self) -> None:
        settings = self.settings()
        self.assertEqual(settings["GF_PLUGINS_PREINSTALL_DISABLED"], "true")
        self.assertNotIn("GF_INSTALL_PLUGINS", settings)

    def test_every_dashboard_file_belongs_to_one_folder(self) -> None:
        # Grafana deletes a dashboard when its provider's name or its file's path changes.
        config = YAML(typ="safe").load(self.named("ConfigMap", "grafana-dashboard-providers")["data"]["providers.yaml"])
        folders = {(item["name"], item["options"]["path"]): item["folder"] for item in config["providers"]}
        self.assertEqual(folders, {("default", "/var/lib/grafana/dashboards/auto"): "Archive",
                                   ("valley-table", "/var/lib/grafana/dashboards/valley-table"): "Valley Table"})
        mounts = [mount["mountPath"] for mount in self.pod()["containers"][0]["volumeMounts"]
                  if mount["name"].startswith("grafana-dashboard-") and mount["name"] != "grafana-dashboard-providers"]
        archived = [path for path in mounts if path.startswith("/var/lib/grafana/dashboards/auto/")]
        self.assertEqual(sorted(set(mounts) - set(archived)), ["/var/lib/grafana/dashboards/valley-table"])
        self.assertEqual(len(archived), len([board for board in self.dashboards() if "valley-table" not in board["tags"]]))

    def test_the_valley_table_dashboard_reads_only_its_own_pods(self) -> None:
        board = next(board for board in self.dashboards() if board["uid"] == "valley-table")
        queries = [target["expr"] for panel in board["panels"] for target in panel["targets"]]
        self.assertTrue(queries)
        for query in queries:
            self.assertIn('namespace="garz-ai"', query)
            self.assertRegex(query, r'deployment="mcallen(-editions)?"|pod=~"mcallen-\.\*"')
        # CPU limits are so far above the use that they would press its lines flat.
        limited = [panel["title"] for panel in board["panels"] if "resource_limits" in json.dumps(panel["targets"])]
        self.assertEqual(limited, ["Memory"])

    def test_every_dashboard_works_without_a_plugin(self) -> None:
        boards = self.dashboards()
        self.assertTrue(boards)
        for board in boards:
            panels = [inner for panel in board["panels"] for inner in (panel, *panel.get("panels", []))]
            self.assertLessEqual({panel["type"] for panel in panels}, BUILT_IN_PANELS, board["title"])


if __name__ == "__main__":
    unittest.main()
