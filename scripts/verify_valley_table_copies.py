#!/usr/bin/env python3
"""Try every situation of two running copies of Valley Table against the chart's own records.

Every release runs two copies for a while, and what is known of each can be incomplete in many ways. This makes every
combination, lets promtool work out the two records on copies, and compares them with the plain definition in this file.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import NamedTuple

from validate_prometheus_config import DEFAULT_CHART_DIR, PROMTOOL_IMAGE

RULES = Path(DEFAULT_CHART_DIR) / "files/prometheus/valley-table.yaml"
NEW, OLD = 8, 7  # editions

# ---- what can be known of one copy


class Page(NamedTuple):
    """The numbers that Prometheus has from a copy's metrics page. None is a number that isn't there."""

    saved: int | None = None
    served: int | None = None
    faults: str | None = None  # the site's count of numbers that it couldn't give: "still", or "rising" since a few minutes ago


class Copy(NamedTuple):
    ready: bool | None  # None: the cluster says nothing about it
    answers: bool | None  # what the last reading of its page gave. None: Prometheus doesn't find the page at all
    page: Page = Page()


PAGES = [Page(*numbers) for numbers in itertools.product((NEW, OLD, None), (NEW, OLD, None), ("still", "rising", None))]
# Prometheus ends a page's numbers as soon as a reading fails. If some lingered all the same, they would count for nothing.
LINGERING = [Page(), Page(NEW, NEW, "still"), Page(NEW, OLD, "still")]
COPIES = [Copy(ready, answers, page) for ready in (True, False, None) for answers in (True, False, None) for page in (PAGES if answers else LINGERING)]
# How many ready copies the deployment counts. "gone" is a cluster that reports on other deployments but not on this one, and
# None is a report without any deployment.
COUNTED = (2, 1, 0, "gone", None)

# ---- the plain definition


def whole(copy: Copy) -> bool:
    return copy.answers is True and copy.page.saved is not None and copy.page.served is not None and copy.page.faults == "still"


def unread(copies: tuple[Copy, ...], counted: int | str | None) -> int | None:
    """Ready copies whose page wasn't read whole. The deployment can know of a ready copy that has no name yet."""
    if counted is None or any(copy.answers is not None and copy.ready is None for copy in copies):
        return None
    ready = [copy for copy in copies if copy.ready]
    return max(len(ready), 0 if counted == "gone" else counted) - sum(map(whole, ready))


def behind(copies: tuple[Copy, ...], counted: int | str | None) -> int | None:
    """Ready copies that serve an older edition than the newest one anywhere. None are behind only if all of them were read."""
    newest = max(copy.page.saved or 0 for copy in copies)
    ready = [copy for copy in copies if copy.ready]
    late = sum(copy.page.served is not None and copy.page.served < newest for copy in ready)
    if late:
        return late
    return 0 if ready and unread(copies, counted) == 0 else None


# ---- the same for promtool: one situation after another on a single timeline

STRETCH = 8  # minutes for each, longer than the five that Prometheus looks back
RECORDS = {"site:valley_table_copies_unread:count": unread, "site:valley_table_copies_behind:count": behind}
CLUSTER, SITE = 'job="kube-state-metrics",namespace="garz-ai"', 'job="kubernetes-pods",namespace="garz-ai"'
DEPLOYMENT = "kube_deployment_status_replicas_available{%s,deployment=\"%s\"}"


def numbers(copy: Copy, pod: str) -> dict[str, int | str | None]:
    """Every series of one copy."""
    return {
        f'kube_pod_status_ready{{{CLUSTER},pod="{pod}",condition="true"}}': None if copy.ready is None else int(copy.ready),
        f'up{{{SITE},pod="{pod}"}}': None if copy.answers is None else int(copy.answers),
        f'valley_table_edition_saved{{{SITE},pod="{pod}"}}': copy.page.saved,
        f'valley_table_edition_served{{{SITE},pod="{pod}"}}': copy.page.served,
        f'valley_table_errors_total{{{SITE},pod="{pod}",kind="metrics"}}': copy.page.faults,
    }


def series(situation: tuple[Copy, Copy, int | str | None]) -> dict[str, int | str | None]:
    first, second, counted = situation
    return {
        **numbers(first, "mcallen-editions-a-1"), **numbers(second, "mcallen-editions-b-1"),
        DEPLOYMENT % (CLUSTER, "mcallen-editions"): None if counted == "gone" else counted,
        DEPLOYMENT % (CLUSTER, "another"): None if counted is None else 1,
    }


def stretch(value: int | str | None) -> str:
    if value is None:
        return f"_x{STRETCH}"
    return {"still": "5x", "rising": "0+1x"}.get(value, f"{value}x") + str(STRETCH - 1)


def as_test(situations: list) -> str:
    rows = [series(situation) for situation in situations]
    checks = []
    for number, situation in enumerate(situations, 1):
        found = {record: rule(situation[:2], situation[2]) for record, rule in RECORDS.items()}
        checks.append({"expr": '{__name__=~"site:valley_table_copies_.+"}', "eval_time": f"{number * STRETCH}m",
                       "exp_samples": [{"labels": record, "value": value} for record, value in found.items() if value is not None]})
    return json.dumps({
        "rule_files": [RULES.name], "evaluation_interval": f"{STRETCH}m",
        "tests": [{"interval": "1m", "promql_expr_test": checks,
                   "input_series": [{"series": name, "values": " ".join(["_", *(stretch(row[name]) for row in rows)])} for name in rows[0]]}],
    })


def promtool(binary: str | None, folder: Path, test: str) -> subprocess.CompletedProcess:
    command = [binary] if binary else ["docker", "run", "--rm", "-u", f"{os.getuid()}:{os.getgid()}", "--entrypoint=promtool",
                                       "-w", "/etc/prometheus/rules", "-v", f"{folder}:/etc/prometheus/rules:ro", PROMTOOL_IMAGE]
    return subprocess.run([*command, "test", "rules", test], cwd=folder, capture_output=True, text=True)


def minutes(duration: str) -> int:
    """A time as promtool prints it, such as 1d2h8m."""
    return sum(int(amount) * {"w": 10080, "d": 1440, "h": 60, "m": 1}[unit] for amount, unit in re.findall(r"(\d+)([wdhm])", duration))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promtool", help="A promtool to run instead of the one in the Prometheus image.")
    args = parser.parse_args()
    # Each pair once, because the records don't know which copy is which.
    situations = [(first, second, counted) for first, second in itertools.combinations_with_replacement(COPIES, 2) for counted in COUNTED]
    records, alerts, _ = RULES.read_text(encoding="utf-8").partition("\n  - name: valley-table-alerts\n")
    if not alerts:
        raise SystemExit(f"{RULES} has no group of alerts after its records")
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / RULES.name).write_text(records, encoding="utf-8")  # the alerts would only take time here
        (Path(folder) / "copies.test.yaml").write_text(as_test(situations), encoding="utf-8")
        done = promtool(args.promtool, Path(folder), "copies.test.yaml")
    output = done.stdout + done.stderr
    wrong = sorted({minutes(found) // STRETCH - 1 for found in re.findall(r"time: ([0-9wdhms]+),", output)})
    for number in wrong[:20]:
        first, second, counted = situations[number]
        expected = {record: rule((first, second), counted) for record, rule in RECORDS.items()}
        print(f"A {first}\nB {second}\ncounted by the deployment: {counted}\nexpected: {expected}\n")
    if done.returncode:
        raise SystemExit(f"{len(wrong)} of {len(situations)} situations differ from the plain definition.\n{output[-1500:] if not wrong else ''}")
    print(f"Both records match the plain definition in all {len(situations)} situations of two copies.")


if __name__ == "__main__":
    main()
