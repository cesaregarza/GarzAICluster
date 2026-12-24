"""Valley Table's pages in Grafana and its alerts, as the chart renders them."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from collections.abc import Iterator
from pathlib import Path

from ruamel.yaml import YAML

CHART = Path(__file__).resolve().parents[1] / "helm" / "garz-observability"
ADDRESS = "https://grafana.garz.ai/d/"
PAGES = {
    "valley-table": "Valley Table", "valley-table-traffic": "Traffic and speed", "valley-table-paid": "Paid features",
    "valley-table-guide": "Guide data", "valley-table-copies": "Running copies", "valley-table-alerts": "Alerts",
}
# The parts of the monitoring itself that the Alerts page shows.
MONITORING = {
    'up{job="kube-state-metrics"}', 'up{job="alertmanager"}',
    'alertmanager_notifications_total{job="alertmanager"}', 'alertmanager_notifications_failed_total{job="alertmanager"}',
}


def selectors(expression: str) -> list[tuple[str, str]]:
    """Every metric a query reads, with its labels if it names any."""
    return re.findall(r"([A-Za-z_:][\w:]*)(?:\{([^}]*)\}|\[)", expression)


def about_valley_table(metric: str, labels: str) -> bool:
    if metric.startswith("route:valley_table_"):  # these records hold nothing else
        return True
    if metric.startswith("ALERTS"):
        return re.search(r'alertname=(~"ValleyTable\.\*"|"ValleyTable\w+")', labels) is not None
    own_pods = r'deployment="mcallen(-editions)?"|pod=~"mcallen-(editions-)?\.\*"'
    return 'namespace="garz-ai"' in labels and (metric.startswith("valley_table_") or re.search(own_pods, labels) is not None)


@unittest.skipUnless(shutil.which("helm"), "helm is required")
class ValleyTableMonitoringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        rendered = subprocess.run(
            ["helm", "template", "garz-observability", str(CHART), "--namespace", "monitoring", "-f", str(CHART / "values-prod.yaml")],
            check=True, capture_output=True, text=True,
        ).stdout
        cls.documents = [doc for doc in YAML(typ="safe").load_all(rendered) if doc]
        cls.maps = {doc["metadata"]["name"]: doc for doc in cls.documents if doc["kind"] == "ConfigMap"}
        cls.pages = {page["uid"]: page for page in map(json.loads, cls.maps["grafana-dashboard-valley-table"]["data"].values())}
        groups = YAML(typ="safe").load(cls.maps["prometheus-rules"]["data"]["valley-table.yaml"])["groups"]
        cls.rules = [rule for group in groups for rule in group["rules"]]
        cls.alerts = {rule["alert"]: rule for rule in cls.rules if "alert" in rule}

    def queries(self) -> Iterator[tuple[str, dict]]:
        """Every query on every page, with the name of its panel."""
        for page in self.pages.values():
            for item in [*page["panels"], *page.get("annotations", {}).get("list", [])]:
                for target in item.get("targets", [item] if "expr" in item else []):
                    yield f"{page['title']} / {item.get('title', item.get('name'))}", target

    def test_the_pages_lead_to_each_other_and_keep_the_time_range(self) -> None:
        self.assertEqual({uid: page["title"] for uid, page in self.pages.items()}, PAGES)
        for page in self.pages.values():
            self.assertEqual(page["tags"], ["valley-table"])
            [buttons] = page["links"]
            self.assertEqual((buttons["type"], buttons["tags"], buttons["keepTime"]), ("dashboards", ["valley-table"], True))
            for uid, rest in re.findall(r"/d/([\w-]+)([^\")]*)", json.dumps(page)):
                self.assertIn(uid, PAGES)
                self.assertEqual(rest, "?${__url_time_range}")

    def test_every_number_says_what_is_bad_and_every_page_how_far_back_it_goes(self) -> None:
        [prometheus] = [doc for doc in self.documents if doc["kind"] == "StatefulSet"]
        [kept] = [arg.split("=")[1] for arg in prometheus["spec"]["template"]["spec"]["containers"][0]["args"] if "retention.time" in arg]
        for page in self.pages.values():
            for panel in page["panels"]:
                if panel["type"] != "text":
                    self.assertGreater(len(panel["description"]), 40, f"{page['title']} / {panel['title']}")
            words = " ".join(panel["options"]["content"] for panel in page["panels"] if panel["type"] == "text")
            self.assertIn(f"Numbers go back {kept.removesuffix('d')} days", words, page["title"])

    def test_the_paid_page_says_whose_limits_it_shows(self) -> None:
        self.assertEqual(self.pages["valley-table-paid"]["panels"][0]["options"]["content"],
                         "**Each running copy has its own limits, and starts counting again when it restarts. They are not a cap on the total spending.**")

    def test_every_query_is_about_valley_table(self) -> None:
        for panel, target in self.queries():
            found = selectors(target["expr"])
            self.assertTrue(found, panel)
            for metric, labels in found:
                self.assertTrue(about_valley_table(metric, labels) or f"{metric}{{{labels}}}" in MONITORING, f"{panel}: {metric}{{{labels}}}")

    def test_the_clusters_own_checks_are_never_counted_as_requests(self) -> None:
        expressions = [target["expr"] for _, target in self.queries()] + [rule["expr"] for rule in self.rules]
        counted = [labels for expression in expressions for metric, labels in selectors(expression)
                   if metric.startswith(("valley_table_requests_total", "valley_table_request_seconds"))]
        self.assertTrue(counted)
        for labels in counted:
            self.assertRegex(labels, r'route!="health"|route!~"health\|')

    def test_charts_over_time_read_the_records_and_not_every_series(self) -> None:
        # Every release starts new series. Two weeks of them are too slow to add up for each point of a chart.
        for panel, target in self.queries():
            if not target.get("instant"):
                self.assertNotRegex(target["expr"], r"valley_table_(requests_total|request_seconds_bucket)", panel)

    def test_hourly_bars_reach_the_hour_that_is_still_running(self) -> None:
        # Grafana asks only for full hours. A bar that looks back from one would leave out the newest faults.
        hourly = [panel for page in self.pages.values() for panel in page["panels"]
                  if panel.get("fieldConfig", {}).get("defaults", {}).get("custom", {}).get("drawStyle") == "bars"]
        self.assertTrue(hourly)
        for panel in hourly:
            self.assertEqual((panel["interval"], panel["fieldConfig"]["defaults"]["custom"]["barAlignment"]), ("1h", 1), panel["title"])
            self.assertIn("The last bar is the hour so far.", panel["description"], panel["title"])
            for target in panel["targets"]:
                self.assertEqual(re.findall(r"\[\w+\](?: offset -?\w+)?", target["expr"]), ["[1h] offset -1h"], panel["title"])

    def test_every_alert_says_what_is_wrong_and_opens_the_page_that_explains_it(self) -> None:
        self.assertEqual(len(self.alerts), 5)
        for name, alert in self.alerts.items():
            self.assertIn(alert["labels"]["severity"], ("critical", "warning"), name)
            self.assertEqual(alert["labels"]["service"], "valley-table", name)
            self.assertTrue(alert["annotations"]["summary"] and alert["annotations"]["description"], name)
            self.assertIn(alert["annotations"]["dashboard"].removeprefix(ADDRESS), PAGES, name)

    def test_every_alert_is_tried_both_firing_and_silent(self) -> None:
        cases = YAML(typ="safe").load(CHART / "tests" / "valley-table-alerts.test.yaml")["tests"]
        checks = [check for case in cases for check in case["alert_rule_test"]]
        for fires in (True, False):
            self.assertEqual({check["alertname"] for check in checks if bool(check["exp_alerts"]) is fires}, set(self.alerts))

    def test_the_pages_fit_in_one_configmap(self) -> None:
        # Applying an object also keeps a copy of it in an annotation, and annotations end at 256 KiB.
        self.assertLess(len(json.dumps(self.maps["grafana-dashboard-valley-table"])), 200 * 1024)


if __name__ == "__main__":
    unittest.main()
