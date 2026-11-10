"""Private evidence intake. No network, provider SDK, inference or vault writes."""

from native_sessions import selected_session
from contextlib import closing, contextmanager
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import tempfile
import shutil
import zipfile


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@contextmanager
def database(path):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.parent.stat().st_mode & 0o077 or path.parent.is_symlink() or path.is_symlink():
        raise ValueError("Use a private directory (mode 0700) for the evidence database")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    con = sqlite3.connect(path, timeout=15)
    try:
        con.row_factory = sqlite3.Row
        con.executescript("""
            CREATE TABLE IF NOT EXISTS versions (
              id TEXT PRIMARY KEY, source_key TEXT NOT NULL, provider TEXT NOT NULL,
              account TEXT NOT NULL, domain TEXT NOT NULL, external_id TEXT NOT NULL,
              title TEXT NOT NULL, payload TEXT NOT NULL, kind TEXT NOT NULL,
              received TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,source_updated REAL NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS version_source ON versions(source_key);
            CREATE TABLE IF NOT EXISTS publications (
              packet TEXT PRIMARY KEY, note TEXT NOT NULL, revision TEXT NOT NULL, reviewed_json TEXT NOT NULL,
              created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)
        if "source_updated" not in {col[1] for col in con.execute("PRAGMA table_info(versions)")}:
            with con:
                con.execute(
                    "ALTER TABLE versions ADD COLUMN source_updated REAL NOT NULL DEFAULT 0"
                )
        con.execute(
            "CREATE INDEX IF NOT EXISTS versions_queue ON versions(account,source_key,source_updated DESC)"
        )
        with con:
            yield con
    finally:
        con.close()


def array_records(stream):
    """Read an export array incrementally, retaining at most one conversation plus a block."""
    decoder = json.JSONDecoder()
    buf = ""

    def more(size=65536):
        nonlocal buf
        part = stream.read(size)
        buf += part
        if len(buf) > 128 * 1024 * 1024:
            raise ValueError("One conversation exceeds the 128 Mi-character limit")
        return bool(part)

    def trim():
        nonlocal buf
        buf = buf.lstrip()
        while not buf and more():
            buf = buf.lstrip()

    trim()
    if not buf.startswith("["):
        raise ValueError("Expected an array of conversations")
    buf = buf[1:]
    trim()
    if not buf.startswith("]"):
        while True:
            while True:
                try:
                    obj, end = decoder.raw_decode(buf)
                    break
                except json.JSONDecodeError:
                    if not more(max(65536, min(len(buf), 4 * 1024 * 1024))):
                        raise ValueError("Incomplete conversation export") from None
            yield obj
            buf = buf[end:]
            trim()
            if buf.startswith("]"):
                break
            if not buf.startswith(","):
                raise ValueError("Invalid conversation array")
            buf = buf[1:]
            trim()
    buf = buf[1:]
    trim()
    if buf:
        raise ValueError("Trailing data after the conversation export")


def identity(provider, account, external_id, kind):
    if kind == "portable":
        kind = "conversation" if provider == "chatgpt" else "native"
    return digest([provider, account, external_id, kind])


def store(con, provider, account, domain, external_id, title, payload, kind):
    if not all(
        isinstance(v, str) and 0 < len(v.strip()) <= 256
        for v in (provider, account, domain, external_id)
    ):
        raise ValueError("A stable provider, account, domain and source ID are required")
    key = identity(provider, account, external_id, kind)
    previous = con.execute(
        "SELECT domain FROM versions WHERE source_key=? LIMIT 1", (key,)
    ).fetchone()
    if previous and previous[0] != domain:
        raise ValueError("Source already belongs to a different domain")
    revision = digest([key, payload])
    stamp = payload.get("update_time") if isinstance(payload, dict) else None
    stamp = stamp if isinstance(stamp, (float, int)) and math.isfinite(stamp) else 0
    return con.execute(
        """INSERT OR IGNORE INTO versions
        (id,source_key,provider,account,domain,external_id,title,payload,kind,source_updated)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (
            revision,
            key,
            provider,
            account,
            domain,
            external_id,
            str(title or "Untitled")[:500],
            json.dumps(payload, ensure_ascii=False),
            kind,
            stamp,
        ),
    ).rowcount


def import_file(
    con, path, account, domain, provider="chatgpt", kind="conversations", source_id=None
):
    path = Path(path)
    count = added = 0
    selected = {}

    def ingest(stream, name, form):
        nonlocal count, added
        if form == "portable":
            raw = stream.read(128 * 1024 * 1024 + 1)
            if len(raw) > 128 * 1024 * 1024:
                raise ValueError("Portable source exceeds 128 Mi characters")
            data = json.loads(raw)
            if (
                not isinstance(data, dict)
                or data.get("schema") != "mnemos.conversation/1"
                or data.get("provider") != provider
            ):
                raise ValueError("Expected a mnemos.conversation/1 from the selected provider")
            ident = data.get("session_id")
            if source_id and source_id != ident:
                raise ValueError("Wrong selected session")
            if data.get("coverage") not in ("visible conversation", "partial context"):
                raise ValueError(
                    "Set coverage to partial context for excerpts, or visible conversation only when all visible turns are supplied."
                )
            if not isinstance(data.get("turns"), list) or not data["turns"]:
                raise ValueError("Supply visible conversation turns")
            seen = set()
            for turn in data["turns"]:
                if (
                    not isinstance(turn, dict)
                    or not isinstance(turn.get("id"), str)
                    or not turn["id"]
                    or turn["id"] in seen
                    or turn.get("role") not in ("user", "assistant")
                    or not isinstance(turn.get("text"), str)
                    or not turn["text"].strip()
                ):
                    raise ValueError("Invalid or duplicate conversation turn")
                seen.add(turn["id"])
            payload = {
                "coverage": data["coverage"],
                "update_time": data.get("update_time", 0),
                "title": data.get("title"),
                "turns": [
                    {"id": t["id"], "role": t["role"], "text": t["text"], "branch": "recorded"}
                    for t in data["turns"]
                ],
            }
            added += store(
                con, provider, account, domain, ident, data.get("title"), payload, "portable"
            )
            key = identity(provider, account, ident, "portable")
            selected.update(conversation_id=key, version=digest([key, payload]))
            count += 1
        elif form == "native":
            ident, payload = selected_session(stream, provider)
            if source_id and ident != source_id:
                raise ValueError("File does not match the selected conversation ID")
            added += store(
                con,
                provider,
                account,
                domain,
                ident,
                payload.get("title") or f"{provider} {ident}",
                payload,
                "native",
            )
            key = digest([provider, account, ident, "native"])
            selected.update(conversation_id=key, version=digest([key, payload]))
            count += 1
        elif form == "conversations":
            if provider != "chatgpt":
                raise ValueError("Use session or memory format for other providers")
            for obj in array_records(stream):
                if not isinstance(obj, dict) or not isinstance(obj.get("mapping"), dict):
                    raise ValueError("Unrecognized conversation record")
                ident = obj.get("conversation_id") or obj.get("id")
                if source_id and ident != source_id:
                    continue
                added += store(
                    con, provider, account, domain, ident, obj.get("title"), obj, "conversation"
                )
                if source_id:
                    key = digest([provider, account, ident, "conversation"])
                    selected.update(conversation_id=key, version=digest([key, obj]))
                count += 1
        else:
            raw = stream.read(16_000_001)
            if not raw.strip() or len(raw) > 16_000_000:
                raise ValueError("Empty or oversized session/memory file")
            added += store(con, provider, account, domain, source_id or name, name, raw, form)
            count += 1

    if zipfile.is_zipfile(path):
        if kind != "conversations":
            raise ValueError("Use a text file for an individual session or memory")
        with zipfile.ZipFile(path) as archive:
            members = []
            for item in archive.infolist():
                name = PurePosixPath(item.filename).name
                if re.fullmatch(r"conversations(?:[-_]\d+)?\.json", name, re.I):
                    members.append((item, "conversations"))
                elif not source_id and re.fullmatch(
                    r"(?:user[-_])?(?:saved[-_])?memor(?:y|ies)\.(?:json|txt|md)", name, re.I
                ):
                    members.append((item, "memory"))
            if not members:
                raise ValueError("Archive contains no recognized conversation or memory files")
            for item, form in members:
                with (
                    archive.open(item) as raw,
                    io.TextIOWrapper(raw, encoding="utf-8-sig") as stream,
                ):
                    ingest(stream, item.filename, form)
    else:
        with path.open(encoding="utf-8-sig") as stream:
            ingest(stream, path.name, kind)
    if source_id and not count:
        raise ValueError("Selected conversation was absent")
    return {"records": count, "added_versions": added, "already_present": count - added, **selected}


def turns(row):
    """Expose available user/assistant text. Preserve alternate branches and nontext metadata privately."""
    value = json.loads(row["payload"])
    if row["kind"] in ("native", "portable"):
        yield from value["turns"]
        return
    if row["kind"] == "handoff":
        for index, claim in enumerate(value["items"], 1):
            yield {
                "id": str(index),
                "role": "contributor",
                "branch": "supplied",
                "text": claim["evidence"],
            }
        return
    if row["kind"] != "conversation":
        yield {"id": "text", "role": "source", "branch": "supplied", "text": value}
        return
    mapping = value["mapping"]
    node = value.get("current_node")
    active = set()
    while node in mapping and node not in active:
        active.add(node)
        node = mapping[node].get("parent")
    for ident, item in mapping.items():
        message = item.get("message") or {}
        role = (message.get("author") or {}).get("role")
        if role not in {"user", "assistant"} or (message.get("metadata") or {}).get(
            "is_visually_hidden_from_conversation"
        ):
            continue
        content = message.get("content") or {}
        if content.get("content_type", "text") not in ("text", "multimodal_text") or message.get(
            "recipient"
        ) not in (None, "all"):
            continue
        parts = content.get("parts", [])
        text = "\n".join(p for p in parts if isinstance(p, str))
        attachments = [
            {"name": str(a.get("name", ""))[:250], "type": "file"}
            for a in (message.get("metadata") or {}).get("attachments", [])
            if isinstance(a, dict)
        ]
        attachments.extend(
            {"type": p["content_type"]}
            for p in parts
            if isinstance(p, dict)
            and p.get("content_type")
            in ("image_asset_pointer", "audio_asset_pointer", "video_container")
        )
        if attachments and not text.strip():
            text = "[Attachment]"
        if text.strip():
            yield {
                **({"attachments": attachments} if attachments else {}),
                "id": ident,
                "role": role,
                "branch": (
                    "active" if ident in active else "alternate" if active else "unspecified"
                ),
                "text": text,
            }


def archive_evidence(db, stream):
    """Write a consistent SQLite image, including committed changes from concurrent connections."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "evidence.sqlite"
        with closing(sqlite3.connect(path)) as target:
            db.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Private archive failed integrity check")
        with path.open("rb") as source:
            shutil.copyfileobj(source, stream, length=1024 * 1024)


def read_cited_conversation(dbpath, note, version, start=0, offset=0):
    """Private owner view of the visible turns in an explicitly published source version."""
    from note_identity import editable_shared

    if not (re.fullmatch(r"owner/[0-9a-f]{32}", note) or editable_shared(note)) or not re.fullmatch(
        "[0-9a-f]{64}", version
    ):
        raise ValueError("Invalid source")
    if start < 0 or offset < 0:
        raise ValueError("Invalid cursor")
    with closing(sqlite3.connect(Path(dbpath).resolve().as_uri() + "?mode=ro", uri=True)) as con:
        con.row_factory = sqlite3.Row
        published = any(
            any(c["version"] == version for c in json.loads(row[0])["claims"])
            for row in con.execute("SELECT reviewed_json FROM publications WHERE note=?", (note,))
        )
        if not published:
            raise ValueError("Source unavailable")
        row = con.execute("SELECT * FROM versions WHERE id=?", (version,)).fetchone()
        if not row:
            raise ValueError("Source unavailable")
        result = {"provider": row["provider"], "title": row["title"], "turns": [], "next": None}
        remaining = 12000
        for position, turn in enumerate(turns(row)):
            if position < start:
                continue
            if position != start:
                offset = 0
            if remaining == 0 or len(result["turns"]) >= 20:
                result["next"] = [position, offset]
                break
            if offset > len(turn["text"]):
                raise ValueError("Invalid cursor")
            part = turn["text"][offset : offset + remaining]
            result["turns"].append({**turn, "text": part})
            remaining -= len(part)
            if offset + len(part) < len(turn["text"]):
                result["next"] = [position, offset + len(part)]
                break
        return result
