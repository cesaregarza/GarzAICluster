"""Checks grafana.db for grafana_volume.py, from a short-lived pod in the folder that holds the file.

It only reads. The last line printed is a JSON report.
"""

import hashlib
import json
import os
import sqlite3
import sys

DATABASE = "grafana.db"
SIDECARS = ("grafana.db-journal", "grafana.db-wal", "grafana.db-shm")


class Stop(Exception):
    """This database can't be backed up or started as it is."""


def digest(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def sound(path):
    """SQLite's own check of the whole file. Two equal checksums can both belong to a broken file."""
    try:
        database = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        found = database.execute("PRAGMA integrity_check").fetchall()
        database.close()
    except sqlite3.DatabaseError:
        return False
    return found == [("ok",)]


def check(expected=None):
    """The checksum and size of the database, which must be whole. If a checksum is given, it must be that exact file."""
    if not os.path.exists(DATABASE):
        raise Stop(f"there is no {DATABASE} on this volume")
    # SQLite reads these together with the database, so its checksum alone says nothing while one is there.
    left = [path for path in SIDECARS if os.path.lexists(path)]
    if left:
        raise Stop(f"Grafana did not close its database cleanly, it left {', '.join(left)}")
    sha256 = digest(DATABASE)
    if expected and sha256 != expected:
        raise Stop(f"{DATABASE} is not the file in the receipt")
    if not sound(DATABASE):
        raise Stop(f"{DATABASE} fails SQLite's integrity check")
    return {"sha256": sha256, "bytes": os.path.getsize(DATABASE)}


if __name__ == "__main__":
    try:
        print(json.dumps(check(*sys.argv[1:])))
    except (Stop, OSError) as reason:
        print(json.dumps({"stopped": str(reason)}))
        sys.exit(1)
