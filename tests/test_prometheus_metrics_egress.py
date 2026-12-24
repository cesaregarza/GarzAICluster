from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from ruamel.yaml import YAML


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from valley_table_names import EDITIONS, TABLES  # noqa: E402


def pod_labels(chart: str, deployment: str) -> dict[str, str]:
    """The labels a chart gives the pods of one deployment."""
    rendered = subprocess.run(["helm", "template", chart, f"helm/{chart}"], cwd=ROOT, check=True, text=True, capture_output=True).stdout
    [found] = [doc for doc in YAML(typ="safe").load_all(rendered) if doc and doc["kind"] == "Deployment" and doc["metadata"]["name"] == deployment]
    return found["spec"]["template"]["metadata"]["labels"]


def render(*overrides: str, production: bool = True) -> list[dict]:
    command = ["helm", "template", "splattop-prod", "helm/garz-observability"]
    if production:
        command.extend(["-f", "helm/garz-observability/values-prod.yaml"])
    for override in overrides:
        command.extend(["--set", override])
    result = subprocess.run(command, cwd=ROOT, check=True, text=True, capture_output=True)
    return [doc for doc in YAML(typ="safe").load_all(result.stdout) if doc]


class PrometheusMetricsEgressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.production = render()

    def test_pod_metrics_require_both_namespace_and_workload_on_exact_port(self) -> None:
        policy = next(doc for doc in self.production if doc["metadata"]["name"] == "prometheus-ingress-egress")
        cert_manager = []
        mandate = []
        for rule in policy["spec"]["egress"]:
            for peer in rule.get("to", []):
                namespace = peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
                if namespace == "cert-manager":
                    self.assertEqual(len(rule["to"]), 1)
                    cert_manager.append((peer["podSelector"]["matchLabels"], rule["ports"]))
                elif namespace == "agent-control-plane":
                    self.assertEqual(len(rule["to"]), 1)
                    mandate.append((peer["podSelector"]["matchLabels"], rule["ports"]))
        self.assertEqual(cert_manager, [
            ({
                "app.kubernetes.io/name": "cert-manager",
                "app.kubernetes.io/component": "controller",
            }, [{"protocol": "TCP", "port": 9402}]),
            ({
                "app.kubernetes.io/name": "cainjector",
                "app.kubernetes.io/component": "cainjector",
            }, [{"protocol": "TCP", "port": 9402}]),
            ({
                "app.kubernetes.io/name": "webhook",
                "app.kubernetes.io/component": "webhook",
            }, [{"protocol": "TCP", "port": 9402}]),
        ])
        self.assertEqual(mandate, [({
                "app.kubernetes.io/name": "agent-control-plane",
                "app.kubernetes.io/instance": "agent-control-plane",
                "app.kubernetes.io/component": "api",
            }, [{"protocol": "TCP", "port": 9090}])])

    def test_the_restaurant_guides_live_pods_and_no_others_are_read(self) -> None:
        pods = {deployment: pod_labels("mcallen", deployment) for deployment in ("mcallen", EDITIONS)}
        # The site with tables is off in its chart, so its labels are written out here.
        pods[TABLES] = {"app.kubernetes.io/name": TABLES, "app.kubernetes.io/component": "web"}
        policy = next(doc for doc in self.production if doc["metadata"]["name"] == "prometheus-ingress-egress")
        read = []
        for rule in policy["spec"]["egress"]:
            if "garz-ai" in str(rule.get("to")):
                self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 9109}])
                [peer] = rule["to"]
                self.assertEqual(peer["namespaceSelector"], {"matchLabels": {"kubernetes.io/metadata.name": "garz-ai"}})
                wanted = peer["podSelector"]["matchLabels"].items()
                read.append([deployment for deployment, labels in pods.items() if wanted <= labels.items()])
        self.assertEqual(read, [[EDITIONS], [TABLES]])

    def test_node_metrics_allow_only_prometheus_to_node_metrics_port(self) -> None:
        policy = next(doc for doc in self.production if doc["metadata"]["name"] == "prometheus-egress-node-metrics")
        self.assertEqual(policy["kind"], "CiliumNetworkPolicy")
        self.assertEqual(policy["spec"], {
            "endpointSelector": {"matchLabels": {
                "app.kubernetes.io/name": "splattop",
                "app.kubernetes.io/instance": "splattop-prod",
                "app.kubernetes.io/component": "prometheus",
            }},
            "egress": [{"toEntities": ["host", "remote-node"], "toPorts": [
                {"ports": [{"port": "9090", "protocol": "TCP"}]},
            ]}],
        })

    def test_new_permissions_are_opt_in_outside_production(self) -> None:
        docs = render("monitoring.prometheus.enabled=true", production=False)
        self.assertNotIn("prometheus-egress-node-metrics", [doc["metadata"]["name"] for doc in docs])
        policy = next(doc for doc in docs if doc["metadata"]["name"] == "prometheus-ingress-egress")
        for rule in policy["spec"]["egress"]:
            for peer in rule.get("to", []):
                namespace = peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
                self.assertNotIn(namespace, ("cert-manager", "agent-control-plane"))

    def test_disabling_prometheus_omits_node_metrics_policy(self) -> None:
        docs = render("monitoring.prometheus.enabled=false")
        self.assertNotIn("prometheus-egress-node-metrics", [doc["metadata"]["name"] for doc in docs])

    def test_empty_workload_selector_is_rejected(self) -> None:
        with self.assertRaises(subprocess.CalledProcessError):
            render("monitoring.networkPolicies.prometheus.metricsEgress[0].namespace=cert-manager",
                   "monitoring.networkPolicies.prometheus.metricsEgress[0].port=9402",
                   "monitoring.prometheus.enabled=true", production=False)


if __name__ == "__main__":
    unittest.main()
