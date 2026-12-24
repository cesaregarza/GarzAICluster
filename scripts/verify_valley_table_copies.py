#!/usr/bin/env python3
"""Try every situation of two running copies of Valley Table against the chart's own records.

Every release runs two copies for a while, and what is known of each can be incomplete in many ways. While the visitors move
from the site with editions to the one with tables, or back, the two copies are of different sites. This makes every
combination, less a few for two sites that situations_of names. It lets promtool work out the records on copies and the alert
on a site that is down, and compares them with the plain definition in this file.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import re
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from validate_prometheus_config import DEFAULT_CHART_DIR, PROMTOOL_IMAGE
from valley_table_names import EDITIONS, TABLES, on_tables

RULES = Path(DEFAULT_CHART_DIR) / "files/prometheus/valley-table.yaml"
NEW, OLD = 8, 7  # editions, or approved changes in the tables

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
    site: str = EDITIONS  # its deployment


PAGES = [Page(*numbers) for numbers in itertools.product((NEW, OLD, None), (NEW, OLD, None), ("still", "rising", None))]
# Prometheus ends a page's numbers as soon as a reading fails. If some lingered all the same, they would count for nothing.
LINGERING = [Page(), Page(NEW, NEW, "still"), Page(NEW, OLD, "still")]
COPIES = {site: [Copy(ready, answers, page, site) for ready in (True, False, None) for answers in (True, False, None) for page in (PAGES if answers else LINGERING)]
          for site in (EDITIONS, TABLES)}
# How many ready copies the deployments count, together if the two copies are of different sites. "gone" is a cluster that
# reports on other deployments but not on these, and None is a report without any deployment.
COUNTED = (2, 1, 0, "gone", None)


def situations_of(site: str, other: str) -> list[tuple[Copy, Copy, int | str | None]]:
    """Two copies, both of the same site or one of each."""
    if site == other:
        # Each pair once, because the records don't know which copy is which.
        pairs = itertools.combinations_with_replacement(COPIES[site], 2)
    else:
        # The records count copies of two sites together but never compare their pages. So this leaves out the pages with
        # several faults at once: a count of faults that rises or is missing comes with two equal numbers here.
        pairs = itertools.product(*([copy for copy in COPIES[one] if copy.page.faults == "still" or copy.page.saved == copy.page.served] for one in (site, other)))
    return [(first, second, counted) for first, second in pairs for counted in COUNTED]


# ---- the plain definition


def whole(copy: Copy) -> bool:
    return copy.answers is True and copy.page.saved is not None and copy.page.served is not None and copy.page.faults == "still"


def ready_copies(copies: tuple[Copy, ...], counted: int | str | None) -> int | None:
    """Ready copies, by their names or for the deployment. At 0 the site is down. Without a deployment that is certain only if the
    cluster reports on others and no copy is left that nobody calls ready or not ready."""
    named = sum(copy.ready is True for copy in copies)
    if isinstance(counted, int):
        return max(named, counted)
    taken_away = counted == "gone" and not any(copy.answers is not None and copy.ready is None for copy in copies)
    return named or (0 if taken_away else None)


def unread(copies: tuple[Copy, ...], counted: int | str | None) -> int | None:
    """Ready copies whose page wasn't read whole. The deployment can know of a ready copy that has no name yet."""
    if counted is None or any(copy.answers is not None and copy.ready is None for copy in copies):
        return None
    ready = [copy for copy in copies if copy.ready]
    return max(len(ready), 0 if counted == "gone" else counted) - sum(map(whole, ready))


def behind(copies: tuple[Copy, ...], counted: int | str | None) -> int | None:
    """Ready copies that serve something older than the newest that any copy of the same site has. The other site counts something
    else. None are behind only if all of them were read."""
    def newest(site: str) -> int:
        return max(copy.page.saved or 0 for copy in copies if copy.site == site)

    ready = [copy for copy in copies if copy.ready]
    late = sum(copy.page.served is not None and copy.page.served < newest(copy.site) for copy in ready)
    if late:
        return late
    return 0 if ready and unread(copies, counted) == 0 else None


# ---- the same for promtool: one situation after another on a single timeline

STRETCH = 8  # minutes for each, longer than the five that Prometheus looks back
ON_ONE_TIMELINE = 5000  # situations. A promtool works on one processor, so all of them on one timeline would take minutes
READY = "site:valley_table_copies_ready:count"
RECORDS = {READY: ready_copies, "site:valley_table_copies_unread:count": unread, "site:valley_table_copies_behind:count": behind}
ASKED = '{__name__=~"site:valley_table_copies_.+"} or count by (alertname) (ALERTS)'  # an alert counts from its first minute
CLUSTER, SITE = 'job="kube-state-metrics",namespace="garz-ai"', 'job="kubernetes-pods",namespace="garz-ai"'
DEPLOYMENT = "kube_deployment_status_replicas_available{%s,deployment=\"%s\"}"


def numbers(copy: Copy, name: str) -> dict[str, int | str | None]:
    """Every series of one copy."""
    pod = f"{EDITIONS}-{name}"
    found = {
        f'kube_pod_status_ready{{{CLUSTER},pod="{pod}",condition="true"}}': None if copy.ready is None else int(copy.ready),
        f'up{{{SITE},pod="{pod}"}}': None if copy.answers is None else int(copy.answers),
        f'valley_table_edition_saved{{{SITE},pod="{pod}"}}': copy.page.saved,
        f'valley_table_edition_served{{{SITE},pod="{pod}"}}': copy.page.served,
        f'valley_table_errors_total{{{SITE},pod="{pod}",kind="metrics"}}': copy.page.faults,
    }
    return found if copy.site == EDITIONS else {on_tables(labels): value for labels, value in found.items()}


def deployments(first: Copy, second: Copy, counted: int | str | None) -> dict[str, int | None]:
    """The ready copies that each site's deployment counts. Those of two sites share the number."""
    if first.site == second.site:
        return {first.site: counted if isinstance(counted, int) else None}
    one, other = {2: (1, 1), 1: (1, 0), 0: (0, 0)}.get(counted, (None, None))
    return {first.site: one, second.site: other}


def series(situation: tuple[Copy, Copy, int | str | None]) -> dict[str, int | str | None]:
    first, second, counted = situation
    return {
        **numbers(first, "a-1"), **numbers(second, "b-1"),
        **{DEPLOYMENT % (CLUSTER, site): count for site, count in deployments(first, second, counted).items()},
        DEPLOYMENT % (CLUSTER, "another"): None if counted is None else 1,
    }


def stretch(value: int | str | None) -> str:
    if value is None:
        return f"_x{STRETCH}"
    return {"still": "5x", "rising": "0+1x"}.get(value, f"{value}x") + str(STRETCH - 1)


def expected(situation: tuple[Copy, Copy, int | str | None]) -> dict[str, int]:
    """Everything that promtool has to find, by its labels."""
    first, second, counted = situation
    found = {record: rule((first, second), counted) for record, rule in RECORDS.items()}
    found['{alertname="ValleyTableDown"}'] = 1 if found[READY] == 0 else None
    return {labels: value for labels, value in found.items() if value is not None}


def as_test(situations: list) -> str:
    rows = [series(situation) for situation in situations]
    checks = [{"expr": ASKED, "eval_time": f"{number * STRETCH}m", "exp_samples": [{"labels": labels, "value": value} for labels, value in expected(situation).items()]}
              for number, situation in enumerate(situations, 1)]
    return json.dumps({
        "rule_files": [RULES.name], "evaluation_interval": f"{STRETCH}m", "group_eval_order": ["valley-table-recording", "valley-table-alerts"],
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


def differing(binary: str | None, folder: Path, number: int, situations: list) -> list:
    """The situations on one timeline in which promtool finds something else than the plain definition says."""
    test = f"copies-{number}.test.yaml"
    (folder / test).write_text(as_test(situations), encoding="utf-8")
    done = promtool(binary, folder, test)
    output = done.stdout + done.stderr
    wrong = sorted({minutes(found) // STRETCH - 1 for found in re.findall(r"time: ([0-9wdhms]+),", output)})
    if done.returncode and not wrong:
        raise SystemExit(f"promtool failed.\n{output[-1500:]}")
    return [situations[place] for place in wrong]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--promtool", help="A promtool to run instead of the one in the Prometheus image.")
    args = parser.parse_args()
    pairs = [situations_of(*sites) for sites in itertools.combinations_with_replacement(COPIES, 2)]
    timelines = [situations[start:start + ON_ONE_TIMELINE] for situations in pairs for start in range(0, len(situations), ON_ONE_TIMELINE)]
    # The other alerts would only take time here.
    rules, others, _ = RULES.read_text(encoding="utf-8").partition("\n      - alert: ValleyTableErrors\n")
    if not others:
        raise SystemExit(f"{RULES} has no ValleyTableErrors after the records and the alert on a site that is down")
    with tempfile.TemporaryDirectory() as folder:
        (Path(folder) / RULES.name).write_text(rules, encoding="utf-8")
        with ThreadPoolExecutor(os.cpu_count()) as pool:
            running = [pool.submit(differing, args.promtool, Path(folder), number, situations) for number, situations in enumerate(timelines)]
            wrong = [situation for timeline in running for situation in timeline.result()]
    for first, second, counted in wrong[:20]:
        print(f"A {first}\nB {second}\ncounted by the deployments: {counted}\nexpected: {expected((first, second, counted))}\n")
    tried = sum(map(len, timelines))
    if wrong:
        raise SystemExit(f"{len(wrong)} of {tried} situations differ from the plain definition.")
    print(f"The records on copies and the alert on a site that is down match the plain definition in all {tried} situations of two copies.")


if __name__ == "__main__":
    main()
