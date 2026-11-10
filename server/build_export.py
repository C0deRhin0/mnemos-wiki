"""Build an approved, revision-pinned MCP document subset from the Wiki's compiled index."""

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import sqlite3
from tempfile import mkdtemp


SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"
    r"|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{50,}|"
    r"sk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{25,}|AKIA[A-Z0-9]{16}|"
    r"xox[baprs]-[A-Za-z0-9-]{15,}|[0-9]+:[A-Za-z0-9_-]{33,})\b"
    r"|\beyJ[A-Za-z0-9_-]{12,}\.eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{16,}\b"
    r"|\b[a-z][a-z0-9+.-]*://[^\s<>'\x22:/]+:[^\s<>'\x22/@]{8,}@"
    r"|\bauthorization\s*:\s*(?:bearer|basic)\s+[a-z0-9+/_=-]{16,}"
    r"|\b(?:password|passphrase|(?:api|private)[ _-]?key|(?:access|refresh|oauth)[ _-]?token|"
    r"client[ _-]?secret)\s*[:=]\s*[`'\x22]?[a-z0-9][a-z0-9+/=_-]{15,}",
    re.IGNORECASE,
)
RAW_TYPES = {"memory", "raw", "raw-transcript", "transcript"}
MAX_TEXT_CHARS = 120_000


def build(source: Path, output: Path) -> Counter:
    if output.exists():
        raise ValueError("Export destination already exists")
    db_path = (source / "wiki-search.sqlite").resolve()
    audit = json.loads((source / "wiki-content-audit.json").read_text())["notes"]
    reviewed = {entry["path"] for entry in audit if entry["quality_severity"] == "acceptable"}
    held = {entry["path"] for entry in audit if entry["quality_severity"] != "acceptable"}
    lint = json.loads((source / "wiki-lint-report.json").read_text())["issues"]
    held.update(
        issue["path"]
        for issue in lint
        if issue["code"]
        in {
            "session-needs-human-review",
            "session-quality-contract-failed",
        }
    )
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as compiled:
        compiled.row_factory = sqlite3.Row
        rows = compiled.execute(
            "SELECT id,path,title,type,privacy,body,links_json,updated,content_hash FROM notes ORDER BY id"
        ).fetchall()

    counts = Counter()
    documents = {}
    for row in rows:
        path = PurePosixPath(row["path"])
        text = row["body"]
        ident = PurePosixPath(row["id"])
        if (
            ident.is_absolute()
            or not ident.parts
            or ".." in ident.parts
            or path.as_posix() != ident.as_posix() + ".md"
        ):
            counts["unsupported-content"] += 1
        elif row["privacy"] != "safe-summary" or row["type"] in RAW_TYPES:
            counts["restricted-class"] += 1
        elif path.as_posix() in held or path.as_posix() not in reviewed:
            counts["review-required"] += 1
        elif not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
            counts["unsupported-content"] += 1
        elif SECRET.search(text) or SECRET.search(row["title"]):
            counts["credential-pattern"] += 1
        else:
            documents[row["id"]] = row
    if not documents or len(documents) > 1000:
        raise ValueError("The approved release must contain 1–1000 notes")
    stage = Path(mkdtemp(prefix=".mnemos-export-", dir=output.parent))
    vault = stage / "notes"
    vault.mkdir(mode=0o755)
    metadata = {}
    with closing(sqlite3.connect(stage / "search.sqlite")) as db:
        db.executescript(
            "CREATE TABLE notes(id TEXT PRIMARY KEY,path TEXT,title TEXT,updated TEXT,type TEXT);"
            "CREATE VIRTUAL TABLE notes_fts USING fts5(id UNINDEXED,title,body);"
        )
        for ident, row in documents.items():
            name = ident + ".md"
            text = row["body"]
            target = vault / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
            links = json.loads(row["links_json"] or "[]")
            metadata[ident] = {
                "revision": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "wiki_revision": row["content_hash"],
                "sources": [link for link in links if isinstance(link, str) and link in documents],
            }
            db.execute(
                "INSERT INTO notes VALUES(?,?,?,?,?)",
                (ident, name, row["title"], row["updated"], row["type"]),
            )
            db.execute("INSERT INTO notes_fts VALUES(?,?,?)", (ident, row["title"], text))
        db.commit()
    (stage / "manifest.json").write_text(json.dumps(metadata), encoding="utf-8")
    stage.chmod(0o700)
    stage.rename(output)
    counts["exported"] = len(documents)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("site_data", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    print(json.dumps(build(options.site_data, options.destination), sort_keys=True))
