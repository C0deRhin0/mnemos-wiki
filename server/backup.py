"""Create a coherent Wiki snapshot and verify its contents on a separate host."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

WIKI_PATHS = (
    "vault",
    "archive",
    "server",
    "ui",
    "src",
    "requirements.txt",
    "site-data",
    "dist/current",
    "runtime/editor-organization",
    "runtime/editor-overlays",
    "runtime/editor-history",
    "runtime/owner-editor",
    "runtime/continuity-private",
)
PRIVATE_DB = "runtime/continuity-private/evidence.sqlite"


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manifest(directory):
    return {
        path.relative_to(directory).as_posix(): file_hash(path)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def copy_sqlite(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src:
        with closing(sqlite3.connect(target)) as dest:
            src.backup(dest)
            if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("SQLite integrity check failed for " + source.name)


def copy_item(source, target):
    if source.is_symlink():
        raise ValueError("Unexpected symlink: " + source.name)
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        for child in source.iterdir():
            if child.name in ("__pycache__", "node_modules") or child.name.endswith(
                ("-wal", "-shm", "-journal", ".lock")
            ):
                continue
            copy_item(child, target / child.name)
    elif source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as stream:
            sqlite_header = stream.read(16) == b"SQLite format 3\x00"
        if sqlite_header:
            copy_sqlite(source, target)
        else:
            shutil.copyfile(source, target)
    else:
        raise ValueError("Unexpected file type: " + source.name)


def snapshot(root, destination):
    from editor_service import Editor
    from intake import database

    editor = Editor(root, "local-owner")
    root = root.resolve()
    destination = destination.resolve()
    if destination.is_relative_to(root):
        raise ValueError("Store snapshots outside the checkout")
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".wiki-snapshot-") as work:
        staging = Path(work)
        with database(root / PRIVATE_DB) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with editor.rebuild_lock(), editor.owner_mutation_lock():
                cutoff = datetime.now(timezone.utc).isoformat()
                for name in WIKI_PATHS:
                    source = root / name
                    if source.exists():
                        if name == "dist/current":
                            source = source.resolve(strict=True)
                            if not source.is_relative_to(root / "dist"):
                                raise ValueError("Publication points outside the Wiki.")
                        copy_item(source, staging / name)
        for name in (PRIVATE_DB, "site-data/wiki-search.sqlite", "dist/current/publication.json"):
            if not (staging / name).exists():
                raise ValueError("Missing required snapshot member " + name)
        info = {"cutoff": cutoff, "sha256": manifest(staging)}
        (staging / "manifest.json").write_text(json.dumps(info, sort_keys=True) + "\n")
        created = False
        try:
            with destination.open("xb") as raw:
                created = True
                with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                    for path in sorted(staging.iterdir()):
                        archive.add(path, arcname=path.name)
                raw.flush()
                os.fsync(raw.fileno())
        except BaseException:
            if created:
                destination.unlink(missing_ok=True)
            raise
    return {
        "cutoff": cutoff,
        "files": len(info["sha256"]),
        "archive_sha256": file_hash(destination),
        "archive_bytes": destination.stat().st_size,
    }


def unpack(source, target):
    if target.exists():
        raise ValueError("Choose an empty, unused restore path.")
    target.mkdir(mode=0o700)
    with tarfile.open(source, "r:gz") as archive:
        for member in archive.getmembers():
            if not (member.isfile() or member.isdir()):
                raise ValueError("Snapshot contains a nonregular member.")
        archive.extractall(target, filter="data")
    info = json.loads((target / "manifest.json").read_text())
    files = manifest(target)
    del files["manifest.json"]
    if files != info["sha256"]:
        raise ValueError("Snapshot manifest verification failed.")
    (target / "runtime/continuity-private").chmod(0o700)
    for name in (PRIVATE_DB, "site-data/wiki-search.sqlite"):
        with closing(sqlite3.connect((target / name).as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Restored SQLite integrity check failed.")
    (target / "runtime/rebuild-on-change.lock").touch()
    current = target / "dist/current"
    restored = target / "dist/.snapshots/restored"
    restored.parent.mkdir()
    current.rename(restored)
    current.symlink_to(".snapshots/restored", target_is_directory=True)
    return {"cutoff": info["cutoff"], "files": len(files), "archive_sha256": file_hash(source)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    make = modes.add_parser("snapshot")
    make.add_argument("root", type=Path)
    make.add_argument("archive", type=Path)
    restore = modes.add_parser("unpack")
    restore.add_argument("archive", type=Path)
    restore.add_argument("target", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    start = time.monotonic()
    data = (
        snapshot(args.root, args.archive)
        if args.mode == "snapshot"
        else unpack(args.archive, args.target.resolve())
    )
    print(json.dumps({**data, "elapsed_seconds": round(time.monotonic() - start, 2)}))


if __name__ == "__main__":
    main()
