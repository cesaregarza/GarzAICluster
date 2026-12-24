"""The names of Valley Table's two sites in Prometheus.

One site takes in whole editions of the guide. The other reads the restaurants from the database's tables. They run side by
side while the visitors move from one to the other, and later either may run alone. So the rules and the pages in
helm/garz-observability read the names of both. Prometheus can't share a list with them, so this is the only other place that
has the pairs: the rule tests and the checks take them from here.
"""

EDITIONS, TABLES = "mcallen-editions", "mcallen-tables"  # the deployments. The names of their pods start with these

# The same number, on the site with editions and on the one with tables. The first two count editions on one and approved
# changes on the other, so they may only be compared within one site.
METRICS = {
    "valley_table_edition_saved": "valley_table_changes_saved",
    "valley_table_edition_served": "valley_table_changes_served",
    "valley_table_edition_problem": "valley_table_update_problem",
    "valley_table_guide_date_timestamp_seconds": "valley_table_evidence_date_timestamp_seconds",
}
# The same value of a label, in that order again.
LABELS = {"route": ("guide", "list"), "kind": ("guide_load", "load")}


def on_tables(text: str) -> str:
    """A text about the site with editions, with the names of the one with tables."""
    pairs = {EDITIONS: TABLES, **METRICS, **{f'{label}="{old}"': f'{label}="{new}"' for label, (old, new) in LABELS.items()}}
    for old, new in pairs.items():
        text = text.replace(old, new)
    return text
