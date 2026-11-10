#!/usr/bin/env python3
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from build_agent_index import write_agent_index
from wiki_common import load_note
from wiki_embeddings import embedding_text, get_default_provider, vector_to_blob

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
INDEX_PATH = PROJECT_ROOT / "vault" / "_meta" / "agent-index.json"
DB_PATH = PROJECT_ROOT / "site-data" / "wiki-search.sqlite"
REBUILD_LOCK_PATH = PROJECT_ROOT / "runtime" / "search-index-rebuild.lock"
DEFAULT_STATE_DB_PATH = PROJECT_ROOT / "runtime" / "imports" / "state.db"
DEFAULT_RAW_DOCUMENT_PATHS = []
MAX_CHUNK_CHARS = 1800
RAW_MESSAGE_MAX_CHARS = 4000
EMBEDDING_BATCH_SIZE = 16

SCHEMA = """
CREATE TABLE IF NOT EXISTS notes (
  id TEXT PRIMARY KEY, path TEXT NOT NULL, title TEXT NOT NULL, type TEXT,
  tags_json TEXT NOT NULL, summary TEXT, body TEXT NOT NULL,
  links_json TEXT NOT NULL, backlinks_json TEXT NOT NULL, confidence TEXT,
  privacy TEXT NOT NULL, updated TEXT, content_hash TEXT NOT NULL, indexed_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
  id UNINDEXED, title, tags, summary, body, tokenize = 'porter unicode61'
);
CREATE TABLE IF NOT EXISTS compiled_chunks (
  id TEXT PRIMARY KEY,
  note_id TEXT NOT NULL,
  path TEXT NOT NULL,
  title TEXT NOT NULL,
  type TEXT,
  tags_json TEXT NOT NULL,
  summary TEXT,
  heading_path TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  body TEXT NOT NULL,
  confidence TEXT,
  privacy TEXT NOT NULL,
  updated TEXT,
  content_hash TEXT NOT NULL,
  indexed_at TEXT NOT NULL,
  FOREIGN KEY(note_id) REFERENCES notes(id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS compiled_chunks_fts USING fts5(
  id UNINDEXED, title, heading_path, body, tokenize = 'porter unicode61'
);
CREATE TABLE IF NOT EXISTS raw_evidence_chunks (
  id TEXT PRIMARY KEY,
  source_type TEXT NOT NULL,
  source_path TEXT,
  session_id TEXT,
  message_start_id INTEGER,
  message_end_id INTEGER,
  role TEXT,
  timestamp REAL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  indexed_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS raw_evidence_fts USING fts5(
  id UNINDEXED, title, source_type, body, tokenize = 'porter unicode61'
);
CREATE TABLE IF NOT EXISTS embeddings (
  item_id TEXT PRIMARY KEY,
  item_kind TEXT NOT NULL,
  model TEXT NOT NULL,
  dim INTEGER NOT NULL,
  vector BLOB NOT NULL,
  content_hash TEXT NOT NULL,
  embedded_at TEXT NOT NULL
);
"""


def load_agent_index() -> dict:
    if not INDEX_PATH.exists():
        write_agent_index(PROJECT_ROOT)
    return json.loads(INDEX_PATH.read_text(encoding="utf-8"))


def _migrate_schema(conn: sqlite3.Connection) -> None:
    cols = [row["name"] for row in conn.execute("PRAGMA table_info(embeddings)").fetchall()]
    if cols and ("item_id" not in cols or "item_kind" not in cols):
        conn.execute("DROP TABLE IF EXISTS embeddings")
        conn.executescript("""
        CREATE TABLE embeddings (
          item_id TEXT PRIMARY KEY,
          item_kind TEXT NOT NULL,
          model TEXT NOT NULL,
          dim INTEGER NOT NULL,
          vector BLOB NOT NULL,
          content_hash TEXT NOT NULL,
          embedded_at TEXT NOT NULL
        );
        """)


def connect(db_path: Path = DB_PATH) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate_schema(conn)
    return conn


@contextmanager
def rebuild_lock(lock_path: Path) -> Iterable[bool]:
    """Acquire the global search-index rebuild lock without waiting."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+", encoding="utf-8")
    acquired = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except BlockingIOError:
            pass
        yield acquired
    finally:
        if acquired:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _clean_heading(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text or "Body"


def _split_long_text(text: str, max_chars: int = MAX_CHUNK_CHARS) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]
    parts: list[str] = []
    current = ""
    paragraphs = re.split(r"\n\s*\n", text)
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if len(para) > max_chars:
            if current:
                parts.append(current.strip())
                current = ""
            for start in range(0, len(para), max_chars):
                chunk = para[start : start + max_chars].strip()
                if chunk:
                    parts.append(chunk)
            continue
        candidate = f"{current}\n\n{para}".strip() if current else para
        if len(candidate) > max_chars and current:
            parts.append(current.strip())
            current = para
        else:
            current = candidate
    if current.strip():
        parts.append(current.strip())
    return parts


def extract_compiled_chunks(note: dict) -> list[dict]:
    """Split a compiled vault note into heading-aware, retrieval-sized chunks."""
    body = str(note.get("body") or "")
    lines = body.splitlines()
    chunks: list[dict] = []
    heading_stack: list[tuple[int, str]] = [
        (1, str(note.get("title") or note.get("id") or "Untitled"))
    ]
    section_lines: list[str] = []
    ordinal = 0

    def flush() -> None:
        nonlocal ordinal, section_lines
        section = "\n".join(section_lines).strip()
        section_lines = []
        if not section:
            return
        heading_path = " > ".join(h for _level, h in heading_stack)
        for text in _split_long_text(section):
            ordinal += 1
            chunk_id = f"{note['id']}#chunk-{ordinal:04d}"
            chunks.append(
                {
                    "id": chunk_id,
                    "note_id": note["id"],
                    "path": note["path"],
                    "title": note["title"],
                    "type": note.get("type"),
                    "tags": note.get("tags", []),
                    "summary": note.get("summary", ""),
                    "heading_path": heading_path,
                    "ordinal": ordinal,
                    "body": text,
                    "confidence": note.get("confidence"),
                    "privacy": note.get("privacy", "safe-summary"),
                    "updated": note.get("updated"),
                    "content_hash": _hash_text(
                        f"{note['content_hash']}\n{heading_path}\n{ordinal}\n{text}"
                    ),
                }
            )

    for line in lines:
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            flush()
            level = len(match.group(1))
            title = _clean_heading(match.group(2))
            heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
            heading_stack.append((level, title))
        else:
            section_lines.append(line)
    flush()
    if not chunks and body.strip():
        note2 = dict(note)
        note2["body"] = body.strip()
        chunks.append(
            {
                "id": f"{note['id']}#chunk-0001",
                "note_id": note["id"],
                "path": note["path"],
                "title": note["title"],
                "type": note.get("type"),
                "tags": note.get("tags", []),
                "summary": note.get("summary", ""),
                "heading_path": str(note.get("title") or note.get("id") or "Untitled"),
                "ordinal": 1,
                "body": body.strip()[:MAX_CHUNK_CHARS],
                "confidence": note.get("confidence"),
                "privacy": note.get("privacy", "safe-summary"),
                "updated": note.get("updated"),
                "content_hash": _hash_text(
                    f"{note['content_hash']}\n{body.strip()[:MAX_CHUNK_CHARS]}"
                ),
            }
        )
    return chunks


def _iter_state_db_raw_chunks(state_db_path: Path, indexed_at: str) -> Iterable[dict]:
    if not state_db_path.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{state_db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT m.id, m.session_id, m.role, m.content, m.timestamp,
                   s.source, s.title, s.started_at
            FROM messages m
            LEFT JOIN sessions s ON s.id = m.session_id
            WHERE m.role IN ('user', 'assistant')
              AND m.content IS NOT NULL
              AND length(trim(m.content)) > 0
              AND COALESCE(m.active, 1) = 1
            ORDER BY m.timestamp, m.id
            """
        ).fetchall()
    except Exception:
        return []
    finally:
        try:
            conn.close()
        except Exception:
            pass
    chunks: list[dict] = []
    for row in rows:
        content = str(row["content"] or "").strip()
        if not content:
            continue
        for part_idx, part in enumerate(
            _split_long_text(content[:RAW_MESSAGE_MAX_CHARS], max_chars=1600), start=1
        ):
            source_profile = "default"
            if "/profiles/" in str(state_db_path):
                source_profile = Path(state_db_path).parent.name
            title = row["title"] or f"Session {row['session_id']}"
            title = f"[{source_profile}] {title}"
            item_id = f"session:{row['session_id']}:message:{row['id']}:part:{part_idx}"
            chunks.append(
                {
                    "id": item_id,
                    "source_type": "session_message",
                    "source_path": str(state_db_path),
                    "session_id": row["session_id"],
                    "message_start_id": int(row["id"]),
                    "message_end_id": int(row["id"]),
                    "role": row["role"],
                    "timestamp": float(row["timestamp"] or row["started_at"] or 0),
                    "title": str(title),
                    "body": f"source_profile: {source_profile}\n\n{part}",
                    "content_hash": _hash_text(
                        f"{row['session_id']}:{row['id']}:{part_idx}:{part}"
                    ),
                    "indexed_at": indexed_at,
                }
            )
    return chunks


def _iter_raw_document_chunks(paths: Iterable[Path], indexed_at: str) -> list[dict]:
    chunks: list[dict] = []
    for path in paths:
        if not path.exists() or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for idx, part in enumerate(_split_long_text(text, max_chars=1800), start=1):
            item_id = f"document:{path}:{idx}"
            chunks.append(
                {
                    "id": item_id,
                    "source_type": "raw_document",
                    "source_path": str(path),
                    "session_id": None,
                    "message_start_id": None,
                    "message_end_id": None,
                    "role": None,
                    "timestamp": None,
                    "title": path.name,
                    "body": part,
                    "content_hash": _hash_text(f"{path}:{idx}:{part}"),
                    "indexed_at": indexed_at,
                }
            )
    return chunks


def _insert_compiled_chunk(conn: sqlite3.Connection, chunk: dict, indexed_at: str) -> None:
    conn.execute(
        "INSERT INTO compiled_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            chunk["id"],
            chunk["note_id"],
            chunk["path"],
            chunk["title"],
            chunk.get("type"),
            json.dumps(chunk.get("tags", [])),
            chunk.get("summary", ""),
            chunk["heading_path"],
            chunk["ordinal"],
            chunk["body"],
            chunk.get("confidence"),
            chunk.get("privacy", "safe-summary"),
            chunk.get("updated"),
            chunk["content_hash"],
            indexed_at,
        ),
    )
    conn.execute(
        "INSERT INTO compiled_chunks_fts (id,title,heading_path,body) VALUES (?,?,?,?)",
        (
            chunk["id"],
            chunk["title"],
            chunk["heading_path"],
            chunk["body"],
        ),
    )


def _insert_raw_chunk(conn: sqlite3.Connection, chunk: dict) -> None:
    conn.execute(
        "INSERT INTO raw_evidence_chunks VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            chunk["id"],
            chunk["source_type"],
            chunk.get("source_path"),
            chunk.get("session_id"),
            chunk.get("message_start_id"),
            chunk.get("message_end_id"),
            chunk.get("role"),
            chunk.get("timestamp"),
            chunk["title"],
            chunk["body"],
            chunk["content_hash"],
            chunk["indexed_at"],
        ),
    )
    conn.execute(
        "INSERT INTO raw_evidence_fts (id,title,source_type,body) VALUES (?,?,?,?)",
        (
            chunk["id"],
            chunk["title"],
            chunk["source_type"],
            chunk["body"],
        ),
    )


def _iter_embedding_items(
    safe_notes: Iterable[dict], compiled_chunks: Iterable[dict], raw_chunks: Iterable[dict]
) -> Iterable[dict]:
    for note in safe_notes:
        yield {
            "id": note["id"],
            "kind": "compiled_page",
            "content_hash": note["content_hash"],
            **note,
        }
    for chunk in compiled_chunks:
        # Operational reports keep all output in FTS. One page vector per
        # report avoids thousands of repetitive log-fragment embeddings.
        if chunk.get("type") != "cron-archive":
            yield {
                "id": chunk["id"],
                "kind": "compiled_chunk",
                "content_hash": chunk["content_hash"],
                **chunk,
            }
    for chunk in raw_chunks:
        yield {
            "id": chunk["id"],
            "kind": "raw_evidence_chunk",
            "content_hash": chunk["content_hash"],
            **chunk,
        }


def _embed_and_persist_batch(
    conn: sqlite3.Connection, provider, items: list[dict], indexed_at: str
) -> None:
    texts = [embedding_text(item) for item in items]
    vectors = provider.embed(texts)
    with conn:
        for item, vector in zip(items, vectors):
            conn.execute(
                "REPLACE INTO embeddings VALUES (?,?,?,?,?,?,?)",
                (
                    item["id"],
                    item["kind"],
                    provider.model_name,
                    provider.dim,
                    vector_to_blob(vector),
                    item["content_hash"],
                    indexed_at,
                ),
            )


def rebuild(
    db_path: Path = DB_PATH,
    with_embeddings: bool = False,
    provider=None,
    state_db_path: Path | None = None,
    raw_document_paths: Iterable[Path] | None = None,
    include_raw: bool = True,
    embedding_batch_size: int = EMBEDDING_BATCH_SIZE,
) -> dict:
    if embedding_batch_size < 1:
        raise ValueError("embedding_batch_size must be at least 1")
    with rebuild_lock(REBUILD_LOCK_PATH) as acquired:
        if not acquired:
            return {"status": "skipped", "reason": "rebuild already running"}
        return _rebuild(
            db_path,
            with_embeddings,
            provider,
            state_db_path,
            raw_document_paths,
            include_raw,
            embedding_batch_size,
        )


def _rebuild(
    db_path: Path = DB_PATH,
    with_embeddings: bool = False,
    provider=None,
    state_db_path: Path | None = None,
    raw_document_paths: Iterable[Path] | None = None,
    include_raw: bool = True,
    embedding_batch_size: int = EMBEDDING_BATCH_SIZE,
) -> dict:
    index = load_agent_index()
    indexed_at = datetime.now(timezone.utc).isoformat()
    conn = connect(db_path)
    safe_notes: list[dict] = []
    compiled_chunks: list[dict] = []
    raw_chunks: list[dict] = []
    with conn:
        for table in [
            "notes",
            "notes_fts",
            "compiled_chunks",
            "compiled_chunks_fts",
            "raw_evidence_chunks",
            "raw_evidence_fts",
        ]:
            conn.execute(f"DELETE FROM {table}")
        for meta in index["notes"]:
            if meta.get("privacy") == "sensitive-review":
                continue
            note = load_note(VAULT_DIR / meta["path"], VAULT_DIR)
            note_row = {**meta, "body": note.body, "key_facts": note.key_facts}
            safe_notes.append(note_row)
            conn.execute(
                "INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    meta["id"],
                    meta["path"],
                    meta["title"],
                    meta.get("type"),
                    json.dumps(meta.get("tags", [])),
                    f"[{meta.get('source_profile', 'default')}] {meta.get('summary', '')}",
                    note.body,
                    json.dumps(meta.get("links", [])),
                    json.dumps(meta.get("backlinks", [])),
                    meta.get("confidence"),
                    meta.get("privacy", "safe-summary"),
                    meta.get("updated"),
                    meta["content_hash"],
                    indexed_at,
                ),
            )
            conn.execute(
                "INSERT INTO notes_fts (id,title,tags,summary,body) VALUES (?,?,?,?,?)",
                (
                    meta["id"],
                    f"[{meta.get('source_profile', 'default')}] {meta['title']}",
                    " ".join(
                        meta.get("tags", [])
                        + [
                            f"source_profile:{meta.get('source_profile', 'default')}",
                            f"source_agent_role:{meta.get('source_agent_role', 'unknown')}",
                        ]
                    ),
                    f"[{meta.get('source_profile', 'default')}] {meta.get('summary', '')}",
                    note.body,
                ),
            )
            for chunk in extract_compiled_chunks(note_row):
                compiled_chunks.append(chunk)
                _insert_compiled_chunk(conn, chunk, indexed_at)
        if include_raw:
            if state_db_path is not None:
                raw_chunks.extend(_iter_state_db_raw_chunks(state_db_path, indexed_at))
            doc_paths = (
                DEFAULT_RAW_DOCUMENT_PATHS if raw_document_paths is None else raw_document_paths
            )
            raw_chunks.extend(_iter_raw_document_chunks(doc_paths, indexed_at))
            for chunk in raw_chunks:
                _insert_raw_chunk(conn, chunk)
        live_ids = [
            item["id"] for item in _iter_embedding_items(safe_notes, compiled_chunks, raw_chunks)
        ]
        if live_ids:
            placeholders = ",".join("?" for _ in live_ids)
            conn.execute(f"DELETE FROM embeddings WHERE item_id NOT IN ({placeholders})", live_ids)
        else:
            conn.execute("DELETE FROM embeddings")
    emb_status = {"requested": with_embeddings, "available": False, "warning": None, "rows": 0}
    if with_embeddings:
        try:
            provider = provider or get_default_provider()
            batch: list[dict] = []
            for item in _iter_embedding_items(safe_notes, compiled_chunks, raw_chunks):
                existing = conn.execute(
                    "SELECT content_hash, model FROM embeddings WHERE item_id=?", (item["id"],)
                ).fetchone()
                if (
                    existing
                    and existing["content_hash"] == item["content_hash"]
                    and existing["model"] == provider.model_name
                ):
                    continue
                batch.append(item)
                if len(batch) == embedding_batch_size:
                    _embed_and_persist_batch(conn, provider, batch, indexed_at)
                    batch.clear()
            if batch:
                _embed_and_persist_batch(conn, provider, batch, indexed_at)
                batch.clear()
            emb_status.update(
                {
                    "available": True,
                    "rows": conn.execute("SELECT count(*) FROM embeddings").fetchone()[0],
                }
            )
        except Exception as exc:  # graceful local-first fallback
            emb_status["warning"] = f"embeddings unavailable; continuing FTS-only: {exc}"
            print(f"warning: {emb_status['warning']}", file=sys.stderr)
    conn.close()
    return {
        "notes": len(index["notes"]),
        "indexed_notes": len([n for n in index["notes"] if n.get("privacy") != "sensitive-review"]),
        "chunks": {"compiled_chunks": len(compiled_chunks)},
        "raw_evidence": {"raw_chunks": len(raw_chunks), "enabled": include_raw},
        "db": str(db_path),
        "embeddings": emb_status,
    }


def _like_query(query: str) -> str:
    return f"%{query.lower()}%"


def search_fts(query: str, db_path: Path = DB_PATH, limit: int = 10) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT n.*, bm25(notes_fts) AS rank FROM notes_fts
            JOIN notes n ON n.id = notes_fts.id
            WHERE notes_fts MATCH ?
            ORDER BY rank LIMIT ?
        """,
            (query, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            'SELECT n.*, 0 AS rank FROM notes n WHERE lower(n.title || " " || n.summary || " " || n.body) LIKE ? LIMIT ?',
            (_like_query(query), limit),
        ).fetchall()
    results = []
    for row in rows:
        rank = float(row["rank"])
        score = 1.0 / (1.0 + max(rank, 0.0)) if rank >= 0 else abs(rank)
        results.append(
            {
                "kind": "compiled_page",
                "id": row["id"],
                "path": row["path"],
                "title": row["title"],
                "score": score,
                "summary": row["summary"] or "",
                "privacy": row["privacy"],
            }
        )
    conn.close()
    return results


def search_compiled_chunks(query: str, db_path: Path = DB_PATH, limit: int = 10) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT c.*, bm25(compiled_chunks_fts) AS rank FROM compiled_chunks_fts
            JOIN compiled_chunks c ON c.id = compiled_chunks_fts.id
            WHERE compiled_chunks_fts MATCH ?
            ORDER BY rank LIMIT ?
        """,
            (query, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            """
            SELECT c.*, 0 AS rank FROM compiled_chunks c
            WHERE lower(c.title || ' ' || c.heading_path || ' ' || c.body) LIKE ? LIMIT ?
        """,
            (_like_query(query), limit),
        ).fetchall()
    results = []
    for row in rows:
        rank = float(row["rank"])
        score = 1.0 / (1.0 + max(rank, 0.0)) if rank >= 0 else abs(rank)
        results.append(
            {
                "kind": "compiled_chunk",
                "id": row["id"],
                "note_id": row["note_id"],
                "path": row["path"],
                "title": row["title"],
                "heading_path": row["heading_path"],
                "score": score,
                "summary": row["summary"] or "",
                "excerpt": row["body"][:900],
                "privacy": row["privacy"],
                "confidence": row["confidence"],
                "updated": row["updated"],
            }
        )
    conn.close()
    return results


def search_raw_evidence(query: str, db_path: Path = DB_PATH, limit: int = 10) -> list[dict]:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT r.*, bm25(raw_evidence_fts) AS rank FROM raw_evidence_fts
            JOIN raw_evidence_chunks r ON r.id = raw_evidence_fts.id
            WHERE raw_evidence_fts MATCH ?
            ORDER BY rank LIMIT ?
        """,
            (query, limit),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = conn.execute(
            """
            SELECT r.*, 0 AS rank FROM raw_evidence_chunks r
            WHERE lower(r.title || ' ' || r.source_type || ' ' || r.body) LIKE ? LIMIT ?
        """,
            (_like_query(query), limit),
        ).fetchall()
    results = []
    for row in rows:
        rank = float(row["rank"])
        score = 1.0 / (1.0 + max(rank, 0.0)) if rank >= 0 else abs(rank)
        results.append(
            {
                "kind": "raw_evidence_chunk",
                "id": row["id"],
                "source_type": row["source_type"],
                "source_path": row["source_path"],
                "session_id": row["session_id"],
                "message_start_id": row["message_start_id"],
                "message_end_id": row["message_end_id"],
                "role": row["role"],
                "timestamp": row["timestamp"],
                "title": row["title"],
                "score": score,
                "excerpt": row["body"][:900],
            }
        )
    conn.close()
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-embeddings", action="store_true")
    parser.add_argument("--embedding-batch-size", type=int, default=EMBEDDING_BATCH_SIZE)
    parser.add_argument(
        "--no-raw", action="store_true", help="Do not index local-only raw evidence chunks"
    )
    parser.add_argument("--query")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.query:
        data = {
            "query": args.query,
            "results": search_fts(args.query),
            "compiled_chunks": search_compiled_chunks(args.query),
            "raw_evidence": search_raw_evidence(args.query),
        }
    else:
        data = rebuild(
            with_embeddings=args.with_embeddings,
            state_db_path=None,
            include_raw=not args.no_raw,
            embedding_batch_size=args.embedding_batch_size,
        )
    print(json.dumps(data, indent=2, ensure_ascii=False) if args.json or True else data)


if __name__ == "__main__":
    main()
