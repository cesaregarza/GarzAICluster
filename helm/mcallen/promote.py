#!/usr/bin/env python3
"""Copy the Valley Table runtime files from one app commit into this chart.

Usage
    promote.py /absolute/path/to/valley-table FULL_40_LOWERCASE_COMMIT_SHA
    promote.py --check /absolute/path/to/valley-table FULL_40_LOWERCASE_COMMIT_SHA

Every file is read as a Git blob from the named commit, never from a worktree.
All paths are validated before anything is written. An optional file that the
commit lacks is removed from the chart, so no stale copy ships. SOURCE is
written last. With --check nothing is written and the exit status is 1 when the
chart copy differs from the commit or SOURCE names another revision.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CHART = Path(__file__).resolve().parent
SHA_RE = re.compile(r"[0-9a-f]{40}")
ALLOWED = (
    "site/app.js",
    "site/base.css",
    "site/catalog.py",
    "site/data.json",
    "site/discovery.py",
    "site/favicon.svg",
    "site/foods.py",
    "site/geist-mono.woff2",
    "site/geist.woff2",
    "site/hours.py",
    "site/index.html",
    "site/list.js",
    "site/place.css",
    "site/place.py",
    "site/semantic.py",
    "site/server.py",
    "site/style.css",
    "site/vocabulary.json",
    "site/vocabulary.py",
    "licenses/LICENSE-geist-mono.txt",
    "licenses/LICENSE-geist.txt",
)
# Copied when the commit has them, removed from the chart when it does not.
OPTIONAL = ("site/menu.idx",)
FILE_MODES = {"100644", "100755"}


class PromoteError(Exception):
    pass


def git(repo, *args):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/nonexistent"),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    proc = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        raise PromoteError(f"git {args[0]} failed ({detail})")
    return proc.stdout


def read_commit(repo, sha):
    """Return {path: bytes} for every allowlisted path present, fully validated."""
    resolved = git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{sha}^{{commit}}")
    if resolved.decode("ascii", "replace").strip() != sha:
        raise PromoteError(f"{sha} is not a commit in {repo}")
    files = {}
    for path in ALLOWED + OPTIONAL:
        listing = git(repo, "ls-tree", "-z", "--full-tree", sha, "--", path)
        entries = [e for e in listing.split(b"\0") if e]
        if not entries and path in OPTIONAL:
            continue
        if len(entries) != 1:
            raise PromoteError(f"{path} is missing at {sha}")
        meta, _, name = entries[0].partition(b"\t")
        fields = meta.decode("ascii", "replace").split(" ")
        if name.decode("utf-8", "replace") != path or len(fields) != 3:
            raise PromoteError(f"{path} has an unexpected tree entry")
        mode, kind, oid = fields
        if kind != "blob" or mode not in FILE_MODES:
            raise PromoteError(f"{path} is not a regular file (mode {mode}, type {kind})")
        if not SHA_RE.fullmatch(oid):
            raise PromoteError(f"{path} has an invalid object id")
        body = git(repo, "cat-file", "blob", oid)
        digest = hashlib.sha1(b"blob %d\0" % len(body) + body).hexdigest()
        if digest != oid:
            raise PromoteError(f"{path} content does not match object {oid}")
        if not body:
            raise PromoteError(f"{path} is empty at {sha}")
        files[path] = body
    return files


def target(path):
    dest = CHART / path
    for part in (dest.parent, dest):
        if part.is_symlink():
            raise PromoteError(f"{part} is a symlink")
    if dest.exists() and not dest.is_file():
        raise PromoteError(f"{dest} is not a regular file")
    return dest


def write_atomic(dest, body):
    dest.parent.mkdir(exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def extras():
    """Files in site/ or licenses/ that the allowlist does not name."""
    found = []
    for folder in ("site", "licenses"):
        base = CHART / folder
        if base.is_dir():
            for entry in sorted(base.iterdir()):
                rel = f"{folder}/{entry.name}"
                if rel not in ALLOWED + OPTIONAL and entry.name != "__pycache__":
                    found.append(rel)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pin Valley Table runtime files to one app commit.")
    parser.add_argument("--check", action="store_true", help="compare only and write nothing")
    parser.add_argument("repo", help="absolute path to a valley-table Git repository")
    parser.add_argument("sha", help="full 40 character lowercase commit SHA")
    args = parser.parse_args(argv)

    try:
        repo = Path(args.repo)
        if not repo.is_absolute() or not repo.is_dir():
            raise PromoteError(f"{args.repo} is not an absolute directory path")
        if not SHA_RE.fullmatch(args.sha):
            raise PromoteError(f"{args.sha!r} is not a full 40 character lowercase SHA")
        files = read_commit(repo, args.sha)
        dests = {path: target(path) for path in ALLOWED + OPTIONAL}
        stale = [path for path in OPTIONAL if path not in files and dests[path].exists()]
        source = target("SOURCE")
        pinned = (args.sha + "\n").encode("ascii")

        if args.check:
            problems = []
            if not source.is_file() or source.read_bytes() != pinned:
                problems.append("SOURCE does not name this commit")
            for path, body in files.items():
                dest = dests[path]
                if not dest.is_file():
                    problems.append(f"{path} is missing")
                elif dest.read_bytes() != body:
                    problems.append(f"{path} differs")
            problems.extend(f"{path} is stale, the commit does not have it" for path in stale)
            problems.extend(f"{rel} is not in the allowlist" for rel in extras())
            for problem in problems:
                print(problem, file=sys.stderr)
            if problems:
                return 1
            print(f"chart matches {args.sha}")
            return 0

        for path, body in files.items():
            write_atomic(dests[path], body)
        for path in stale:
            # target() rejected symlinks, so this removes only a regular file.
            dests[path].unlink()
            print(f"removed stale {path}", file=sys.stderr)
        write_atomic(source, pinned)
        for rel in extras():
            print(f"warning, {rel} is not in the allowlist and was left in place", file=sys.stderr)
        print(f"pinned {len(files)} files to {args.sha}")
        return 0
    except (PromoteError, OSError) as exc:
        print(f"promote.py failed, {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
