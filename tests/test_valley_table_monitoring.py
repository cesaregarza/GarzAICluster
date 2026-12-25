"""Valley Table's pages in Grafana and its alerts, as the chart renders them."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

from ruamel.yaml import YAML

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from validate_prometheus_config import load_rule_test_files  # noqa: E402
from valley_table_names import EDITIONS, LABELS, METRICS, TABLES, on_tables  # noqa: E402

CHART = ROOT / "helm" / "garz-observability"
ADDRESS = "https://grafana.garz.ai/d/"
PAGES = {
    "valley-table": "Valley Table", "valley-table-traffic": "Traffic and speed", "valley-table-paid": "Paid features",
    "valley-table-guide": "Guide data", "valley-table-copies": "Running copies", "valley-table-alerts": "Alerts",
}
# The parts of the monitoring itself that the Alerts page shows.
MONITORING = {
    'up{job="prometheus"}', 'up{job="kube-state-metrics"}', 'up{job="alertmanager"}',
    'kube_deployment_status_replicas_available{job="kube-state-metrics"}', 'kube_pod_status_ready{job="kube-state-metrics"}',
    'kube_endpointslice_endpoints{job="kube-state-metrics"}',
    'alertmanager_notifications_total{job="alertmanager"}', 'alertmanager_notifications_failed_total{job="alertmanager"}',
}
# The ways to name the pods and deployments: the older copy, all three together, and the two that visitors may reach.
OWN_PODS = ('deployment="mcallen"', 'pod=~"mcallen-.*"', 'deployment=~"mcallen-(editions|tables)"', 'pod=~"mcallen-(editions|tables)-.*"')
# Numbers that only the site with tables has.
ONLY_ON_TABLES = ("valley_table_places_held_back", "valley_table_database_last_read_timestamp_seconds")
# Who reads the records on the running copies, and the one on the copies that visitors are sent to.
COPY_RECORDS = {
    "site:valley_table_endpoints_ready:count": {
        "ValleyTableDown", "Valley Table / Live site", "Running copies / Live site", "Running copies / Ready for visitors",
        "ValleyTableNumbersMissing", "Alerts / What Prometheus could read",
    },
    # It also counts a copy that waits beside the site, so only the record on unread copies may start from it.
    "site:valley_table_copies_ready:count": set(),
    "site:valley_table_copies_unread:count": {
        "ValleyTableNumbersMissing", "Alerts / Site numbers", "Alerts / What Prometheus could read",
    },
    "site:valley_table_copies_behind:count": {
        "ValleyTableEditionNotServed", "Valley Table / Guide in order", "Guide data / Guide in order",
    },
}


def selectors(expression: str) -> list[tuple[str, str]]:
    """Every metric a query reads, with its labels if it names any. Only a record, with colons in its name, may stand alone."""
    return re.findall(r"([A-Za-z_]\w*:[\w:]+|[A-Za-z_]\w*(?=[{\[]))(?:\{([^}]*)\})?", expression)


def said(tile: dict, value: int | None) -> str:
    """The word a tile shows for a value, or for none."""
    defaults = tile["fieldConfig"]["defaults"]
    for mapping in defaults["mappings"] if value is not None else []:
        options = mapping["options"]
        if mapping["type"] == "value" and str(value) in options:
            return options[str(value)]["text"]
        if mapping["type"] == "range" and options["from"] <= value <= (options["to"] or float("inf")):
            return options["result"]["text"]
    return defaults["noValue"]


def about_valley_table(metric: str, labels: str) -> bool:
    if metric.startswith(("route:valley_table_", "site:valley_table_")):  # these records hold nothing else
        return True
    if metric.startswith("ALERTS"):
        return re.search(r'alertname=(~"ValleyTable\.\*"|"ValleyTable\w+")', labels) is not None
    return 'namespace="garz-ai"' in labels and (metric.startswith("valley_table_") or any(pods in labels for pods in OWN_PODS))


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

    def test_pages_and_alerts_judge_the_copies_by_the_same_records(self) -> None:
        # In a maximum over all copies a healthy one hides the other, "up" only says that a page answered, and the deployment
        # can miss a copy that is ready.
        asked = [(name, rule["expr"]) for name, rule in self.alerts.items()] + [(panel, target["expr"]) for panel, target in self.queries()]
        for record, readers in COPY_RECORDS.items():
            self.assertEqual({name for name, expression in asked if record in expression}, readers)
        for name, expression in asked:
            self.assertNotIn('up{job="kubernetes-pods"', expression, name)
            self.assertNotIn('deployment=~"mcallen-', expression, name)

    def test_whether_the_site_is_down_depends_on_its_service_and_no_other(self) -> None:
        rendered = subprocess.run(["helm", "template", "mcallen", str(ROOT / "helm" / "mcallen")], check=True, capture_output=True, text=True).stdout
        [service] = [doc["metadata"]["name"] for doc in YAML(typ="safe").load_all(rendered) if doc and doc["kind"] == "Service"]
        [expression] = [rule["expr"] for rule in self.rules if rule.get("record") == "site:valley_table_endpoints_ready:count"]
        [pattern] = re.findall(r'endpointslice=~"([^"]+)"', expression)
        # Kubernetes adds a dash and five random letters and digits to the name of a Service.
        self.assertRegex(f"{service}-k7x2p", f"^({pattern})$")
        for other in (EDITIONS, TABLES, f"{service}2", f"another-{service}"):
            self.assertNotRegex(f"{other}-k7x2p", f"^({pattern})$")

    def test_the_tiles_about_copies_ask_what_the_record_tests_try(self) -> None:
        [case] = [case for case in YAML(typ="safe").load(CHART / "tests" / "valley-table-recording.test.yaml")["tests"] if "what the pages make" in case["name"]]
        tried = {check["expr"] for check in case["promql_expr_test"] if "__name__" not in check["expr"]}
        self.assertEqual(len(tried), 2)
        self.assertLessEqual(tried | set(map(on_tables, tried)), {target["expr"] for _, target in self.queries()})

    def test_every_rule_and_every_panel_reads_both_sites(self) -> None:
        asked = defaultdict(str, {rule.get("record") or rule["alert"]: rule["expr"] for rule in self.rules})
        for panel, target in self.queries():
            asked[panel] += "\n" + target["expr"]
        for name, expressions in asked.items():
            found = selectors(expressions)
            self.assertEqual(sorted((METRICS[metric], labels) for metric, labels in found if metric in METRICS),
                             sorted((metric, labels) for metric, labels in found if metric in METRICS.values()), name)
            for label, (on_editions, on_the_other) in LABELS.items():
                for values in re.findall(rf'\b{label}[=!]~?"([^"]*)"', expressions):
                    self.assertEqual(on_editions in values.split("|"), on_the_other in values.split("|"), f"{name}: {values}")
            self.assertNotRegex(expressions, "mcallen-[a-z]", f"{name} names the pods of one site")
        for metric in ONLY_ON_TABLES:
            self.assertEqual({name for name, expressions in asked.items() if metric in expressions},
                             {"site:valley_table_copies_behind:count", "Guide data / Guide problems"})

    def test_both_kinds_of_guide_file_can_be_chosen_and_have_a_name(self) -> None:
        page = self.pages["valley-table-traffic"]
        [choice] = page["templating"]["list"]
        [table] = [panel for panel in page["panels"] if panel["title"] == "Each kind of page"]
        [names] = [options for override in table["fieldConfig"]["overrides"] for setting in override["properties"] if setting["id"] == "mappings"
                   for options in [setting["value"][0]["options"]] if "home" in options]
        for route in LABELS["route"]:
            self.assertIn(f"{names[route]['text']} : {route},", choice["query"])

    def test_no_rule_knows_the_names_of_the_problems(self) -> None:
        # They come from the site's code. A rule that lists them would be silent about the next one.
        for rule in self.rules:
            self.assertNotRegex(rule["expr"], r"\breason[=!]")
        self.assertIn('query "reason:valley_table_problem:max"', self.alerts["ValleyTableEditionNotServed"]["annotations"]["description"])

    def test_no_tile_takes_missing_numbers_for_good_news(self) -> None:
        newest = {0: "Yes", 1: "No", 2: "No", 10: "No", None: "Not known"}
        live = {0: "Down", 1: "Up", 2: "Up", None: "No data"}
        for page, title, words in (
            ("valley-table", "Live site", live),
            ("valley-table-copies", "Live site", live),
            ("valley-table", "Guide in order", newest),
            ("valley-table-guide", "Guide in order", newest),
            ("valley-table-alerts", "Site numbers", {0: "All read", 1: "Not all read", 10: "Not all read", None: "Not known"}),
            ("valley-table-alerts", "Cluster report", {0: "Not read", 1: "Read", None: "No data"}),
        ):
            [tile] = [panel for panel in self.pages[page]["panels"] if panel["title"] == title]
            self.assertEqual({value: said(tile, value) for value in words}, words, f"{page} / {title}")
        # Without a value Grafana takes the first step's color, and green when there are no steps.
        judged = [panel for page in self.pages.values() for panel in page["panels"]
                  if panel["type"] == "bargauge" or panel["type"] == "stat" and panel["options"]["colorMode"] != "none"]
        self.assertGreater(len(judged), 10)
        for panel in judged:
            self.assertEqual(panel["fieldConfig"]["defaults"].get("thresholds", {"steps": [None]})["steps"][0], {"color": "orange", "value": None}, panel["title"])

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

    def test_the_tests_for_the_site_with_editions_run_for_the_one_with_tables_too(self) -> None:
        tests = load_rule_test_files(str(CHART))
        doubled = {name: text for name, text in tests.items() if name.startswith("on-tables.")}
        self.assertEqual(set(doubled), {"on-tables.valley-table-alerts.test.yaml", "on-tables.valley-table-recording.test.yaml"})
        for name, text in doubled.items():
            self.assertNotRegex(text, r'mcallen-editions|valley_table_(edition|guide)|"guide', name)
            self.assertIn("valley_table_changes_served", text, name)

    def test_the_pages_fit_in_one_configmap(self) -> None:
        # Applying an object also keeps a copy of it in an annotation, and annotations end at 256 KiB.
        self.assertLess(len(json.dumps(self.maps["grafana-dashboard-valley-table"])), 200 * 1024)


if __name__ == "__main__":
    unittest.main()
