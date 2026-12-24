"""The file steps of grafana_volume.py. They run in a short-lived pod, in the folder that holds grafana.db.

Nothing here overwrites or drops a file it didn't just make. The last line printed is a JSON report.
"""

import hashlib
import json
import os
import shutil
import sqlite3
import sys

DATABASE = "grafana.db"
SIDECARS = ("grafana.db-journal", "grafana.db-wal", "grafana.db-shm")


class Stop(Exception):
    """A check failed or a file could not be written, so the command went no further."""


def digest(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def require_sound(path):
    """SQLite's own check of the whole file. Two equal checksums can both belong to a broken file."""
    try:
        database = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        found = database.execute("PRAGMA integrity_check").fetchall()
        database.close()
    except sqlite3.DatabaseError as error:
        found = error
    if found != [("ok",)]:
        raise Stop(f"{path} fails SQLite's integrity check")


def require_match(path, sha256):
    if not os.path.exists(path):
        raise Stop(f"{path} is not on this volume")
    if digest(path) != sha256:
        raise Stop(f"{path} does not have the recorded checksum")
    require_sound(path)


def copy(source, target):
    """Make target from source, or leave no trace. It gets its name only once its bytes are on disk and checked."""
    part = target + ".part"
    if os.path.lexists(target) or os.path.lexists(part):
        raise Stop(f"{target} already exists")
    if shutil.disk_usage(".").free < 2 * os.path.getsize(source):
        raise Stop(f"not enough free space to copy {source}")
    with open(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o640), "wb") as out:
        try:
            with open(source, "rb") as file:
                shutil.copyfileobj(file, out)
            out.flush()
            os.fsync(out.fileno())
            if digest(part) != digest(source):
                raise Stop(f"the copy of {source} differs from it")
            os.link(part, target)  # unlike a rename, this refuses a name that exists
        except OSError as error:
            raise Stop(f"could not copy {source}: {error.strerror}") from None
        finally:
            os.unlink(part)


def backup(name):
    """Copy the database to a new name. It must be closed cleanly and sound."""
    left = [path for path in SIDECARS if os.path.lexists(path)]
    if left:
        raise Stop(f"Grafana did not close its database cleanly, it left {', '.join(left)}")
    require_sound(DATABASE)
    copy(DATABASE, name)
    require_sound(name)
    return {"file": name, "sha256": digest(name), "bytes": os.path.getsize(name)}


def check(name, sha256):
    """Prove that a file is the recorded one and sound."""
    require_match(name, sha256)
    return {"file": name, "sha256": sha256}


def restore(name, sha256, attempt):
    """Put a backup in the database's place and keep what was there, with any journal, in a new folder.

    The backup is copied and checked first, and then takes the database's name in one step, so grafana.db is never
    missing and never half written.
    """
    folder, staged = f"replaced-{attempt}", f"{DATABASE}.restoring-{attempt}"
    require_match(name, sha256)
    copy(name, staged)
    require_match(staged, sha256)
    try:
        os.mkdir(folder)
        if os.path.lexists(DATABASE):
            os.link(DATABASE, os.path.join(folder, DATABASE))
        for path in SIDECARS:
            if os.path.lexists(path):
                os.rename(path, os.path.join(folder, path))
        os.replace(staged, DATABASE)
    except OSError as error:
        raise Stop(f"could not swap the database: {error.strerror}. The checked copy is {staged}") from None
    require_match(DATABASE, sha256)
    return {"file": DATABASE, "sha256": sha256, "kept": sorted(os.listdir(folder)), "folder": folder}


COMMANDS = {"backup": backup, "check": check, "restore": restore}

if __name__ == "__main__":
    try:
        print(json.dumps(COMMANDS[sys.argv[1]](*sys.argv[2:])))
    except (Stop, OSError) as reason:
        print(json.dumps({"stopped": str(reason)}))
        sys.exit(1)
