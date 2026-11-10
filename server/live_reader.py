"""Private read-only gateway to the current published Mnemos index."""

import settings

import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import logging
from pathlib import Path, PurePosixPath
import re
import socketserver
import sqlite3
from urllib.parse import urlencode

from space_tree import catalog, project_rows, ancestor_ids
from note_identity import (
    editable_shared,
    checkpoint_page,
    current_checkpoint,
    CATEGORIES,
    category_for,
    verified_sources,
    make_note_identity,
    session_reference,
)
from context_packet import context_response, load_organization, related_notes
from build_export import MAX_TEXT_CHARS, RAW_TYPES, SECRET


MAX_REQUEST = 65536
REVIEW_ISSUES = {"session-needs-human-review", "session-quality-contract-failed"}
CRON_DATE = re.compile(r"cron-archives/20[0-9]{2}-[0-9]{2}-[0-9]{2}\Z")


def current(row, vault, denied, effective, frontmatter):
    ident, relative, title, kind, privacy, text, links, updated, revision = row
    path = PurePosixPath(relative)
    if (
        relative != ident + ".md"
        or path.is_absolute()
        or ".." in path.parts
        or relative in denied
        or privacy != "safe-summary"
        or kind in RAW_TYPES
        or not text.strip()
        or len(text) > MAX_TEXT_CHARS
        or SECRET.search(text)
        or SECRET.search(title)
    ):
        return None
    try:
        source = vault.joinpath(*path.parts)
        markdown = effective(source, vault)
        canonical, body = frontmatter(markdown)
        # Use the index only when it corresponds to the exact current effective source.
        if canonical.get("quality_severity", "acceptable") != "acceptable" or body != text:
            return None
        if hashlib.sha256(markdown.encode()).hexdigest() != revision:
            return None
    except (OSError, ValueError, TypeError):
        return None
    web_id = "owner:" + ident[6:] if ident.startswith("owner/") else "generated:" + ident
    refs = (
        verified_sources(vault.parent / "runtime", ident, text)
        if ident.startswith("owner/") or editable_shared(ident)
        else ([session_reference(ident, title, canonical)] if ident.startswith("sessions/") else [])
    )
    if ident.startswith("sessions/") and not refs:
        refs = [session_reference(ident, title, canonical)]
    return {
        "checkpoint": current_checkpoint(vault.parent / "runtime", ident, text, refs),
        "conversation_sources": refs,
        "id": ident,
        "web_id": web_id,
        "title": title,
        "type": kind,
        "updated": updated,
        "origin": "owner" if ident.startswith("owner/") else "generated",
        "text": text,
        "wiki_revision": revision,
        "revision": hashlib.sha256(text.encode()).hexdigest(),
        "url": settings.ORIGIN + "/?" + urlencode({"id": web_id}),
        "links": json.loads(links or "[]"),
    }


class Reader:
    def __init__(self, root, policy_path, encoder=None):
        self.encoder = encoder
        from wiki_common import parse_frontmatter
        from wiki_effective import read_effective_markdown

        self.root = root
        self.policy_path = policy_path
        self.qualify = (read_effective_markdown, parse_frontmatter)

    def retrieve(self, request):
        root = self.root
        data = root / "site-data"
        index = data / "wiki-search.sqlite"
        report = data / "wiki-lint-report.json"
        publication = root / "dist/current/publication.json"
        with (root / "runtime/rebuild-on-change.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            organization = root / "runtime/editor-organization/spaces.json"
            watched = (index, report, publication, organization, self.policy_path)
            marks = tuple((p.stat().st_ino, p.stat().st_mtime_ns) for p in watched)
            if not marks[0][1] <= marks[1][1] <= marks[2][1]:
                raise ValueError("Publication is still changing")
            issues = json.loads(report.read_text())["issues"]
            denied = {
                i["path"]
                for i in issues
                if i["severity"] == "critical" or i["code"] in REVIEW_ISSUES
            }
            with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.execute("PRAGMA query_only=ON")
                result = self.operation(db, request, denied, marks[0])
            if tuple((p.stat().st_ino, p.stat().st_mtime_ns) for p in watched) != marks:
                raise ValueError("Publication changed during the request")
        return result

    def operation(self, db, request, denied, generation=None):
        fields = "n.id,n.path,n.title,n.type,n.privacy,n.body,n.links_json,n.updated,n.content_hash"
        base = f"SELECT {fields} FROM notes n "
        limit = request.get("limit", 5)
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("Invalid result limit")

        organization = catalog(load_organization(self.root), project_rows(db))
        policies = json.loads(self.policy_path.read_text())["clients"]
        permitted = policies.get(request.get("client"), [])
        if (
            not isinstance(permitted, list)
            or not permitted
            or not all(isinstance(v, str) for v in permitted)
        ):
            raise ValueError("No data grant")
        all_spaces = organization["names"]
        allowed_spaces = {
            k: v
            for k, v in all_spaces.items()
            if "*" in permitted
            or any(parent in permitted for parent in ancestor_ids(k, organization))
        }

        def approved(row):
            if row is None:
                return None
            space = make_note_identity(row[0], row[3], None, None, organization=organization)[
                "space"
            ]["space_id"]
            if space not in allowed_spaces:
                return None
            note = current(row, self.root / "vault", denied, *self.qualify)
            if note is not None:
                note["space_id"] = space
                note["category"] = category_for(note["id"], note["text"], organization)
            return note

        def document(ident):
            if not isinstance(ident, str) or len(ident) > 512:
                return None
            return approved(db.execute(base + "WHERE n.id = ?", (ident,)).fetchone())

        kind = request.get("operation")
        if kind == "browse":
            category = request.get("category")
            conversation = request.get("conversation_id")
            after = request.get("after") or ""
            if (
                category is not None
                and category not in CATEGORIES
                or not isinstance(after, str)
                or len(after) > 512
                or conversation is not None
                and not re.fullmatch(r"[0-9a-f]{64}", conversation)
            ):
                raise ValueError("Invalid browse filter")
            result = []
            for row in db.execute(base + "WHERE n.id>? ORDER BY n.id", (after,)):
                if category and category_for(row[0], row[5], organization) != category:
                    continue
                if conversation and not (
                    row[0].startswith(("owner/", "sessions/")) or editable_shared(row[0])
                ):
                    continue
                note = approved(row)
                if (
                    note is None
                    or conversation
                    and not any(
                        r["conversation_id"] == conversation for r in note["conversation_sources"]
                    )
                ):
                    continue
                if len(result) == limit:
                    return {
                        "results": result,
                        "next_after": result[-1]["id"],
                        "categories": CATEGORIES,
                    }
                result.append({k: note[k] for k in ("id", "title", "category", "url", "revision")})
            return {"results": result, "next_after": None, "categories": CATEGORIES}
        if kind == "related":
            return related_notes(db, request, document, organization, allowed_spaces)
        if kind in {"context", "spaces"}:
            if kind == "spaces":
                return {
                    "spaces": {
                        k: " / ".join(
                            reversed(
                                [
                                    allowed_spaces[p]
                                    for p in ancestor_ids(k, organization)
                                    if p in allowed_spaces
                                ]
                            )
                        )
                        for k in allowed_spaces
                    }
                }
            if any(s not in allowed_spaces for s in (request.get("spaces") or [])):
                raise ValueError("Unavailable space")

            def semantic(query, in_scope):
                def eligible_space(ident):
                    space = make_note_identity(ident, None, None, None, organization=organization)[
                        "space"
                    ]["space_id"]
                    return space in allowed_spaces and in_scope(ident)

                try:
                    return self.encoder.ranks(db, generation, query, eligible_space)
                except (ValueError, RuntimeError, sqlite3.OperationalError):
                    logging.warning("Semantic ranking unavailable. Using lexical retrieval.")
                    return []

            return context_response(
                db, request, document, organization, semantic if self.encoder else None
            )
        if kind in {"search", "recent"}:
            if kind == "search":
                query = request.get("query")
                if not isinstance(query, str) or not query.strip() or len(query) > 200:
                    raise ValueError("Invalid query")
                words = query.strip().split()
                if len(words) > 12:
                    raise ValueError("Invalid query")
                match = " AND ".join('"' + word.replace('"', '""') + '"' for word in words)
                rows = db.execute(
                    base + "JOIN notes_fts f ON n.id=f.id WHERE notes_fts MATCH ? "
                    "ORDER BY bm25(notes_fts),n.id",
                    (match,),
                )
            else:
                if request.get("kind") == "cron-archive":
                    rows = db.execute(
                        base + "WHERE n.id GLOB 'cron-archives/20??-??-??' ORDER BY n.id DESC"
                    )
                elif request.get("kind") is None:
                    rows = db.execute(base + "ORDER BY n.updated DESC,n.id")
                else:
                    raise ValueError("Invalid category")
            results = []
            for row in rows:
                note = approved(row)
                if note is not None:
                    note.pop("links")
                    note["text"] = note["text"][:600]
                    results.append(note)
                    if len(results) == limit:
                        break
            return {"results": results}
        if kind not in {"document", "sources", "transcript"}:
            raise ValueError("Unsupported operation")
        note = document(request.get("document_id"))
        if note is None:
            raise ValueError("Unavailable")
        if kind == "transcript":
            checkpoint = note.get("checkpoint")
            if (
                not checkpoint
                or checkpoint.get("content_policy") == "reviewed-claims"
                or checkpoint["version"] != request.get("version")
            ):
                raise ValueError("Approved session version unavailable")
            return {
                **checkpoint,
                **checkpoint_page(
                    self.root / "runtime",
                    note["id"],
                    checkpoint["version"],
                    request.get("position", 0),
                    request.get("offset", 0),
                ),
            }
        linked = note.pop("links")
        if kind == "document":
            if any(key in request for key in ("cursor", "revision", "page_size")):
                cursor = request.get("cursor", 0)
                size = request.get("page_size", 4000)
                revision = request.get("revision")
                text = note["text"]
                if (
                    type(cursor) is not int
                    or not 0 <= cursor <= len(text)
                    or type(size) is not int
                    or not 1 <= size <= 12000
                    or revision is not None
                    and revision != note["revision"]
                ):
                    raise ValueError("Unavailable page")
                end = min(len(text), cursor + size)
                note.update(
                    text=text[cursor:end],
                    offset=cursor,
                    next_cursor=end if end < len(text) else None,
                )
            return note
        result = []
        for ident in dict.fromkeys(v for v in linked if isinstance(v, str)):
            source = document(ident)
            if source is not None and ident != note["id"]:
                result.append(
                    {
                        key: source[key]
                        for key in ("id", "web_id", "title", "revision", "type", "origin", "url")
                    }
                )
                if len(result) == 20:
                    break
        # Resolve a session link only when this client can read its current checkpoint.
        accessible = {}
        for ref in note["conversation_sources"]:
            key = ref["conversation_id"]
            if key not in accessible:
                checkpoint_id = (
                    "owner/"
                    + hashlib.sha256(
                        json.dumps(["mnemos-session", key], separators=(",", ":")).encode()
                    ).hexdigest()[:32]
                )
                target = document(checkpoint_id)
                accessible[key] = target["id"] if target and target.get("checkpoint") else None
            if accessible[key]:
                ref["session_note_id"] = accessible[key]
        return {
            **{key: note[key] for key in ("id", "web_id", "revision")},
            "category": note["category"],
            "checkpoint": note.get("checkpoint"),
            "conversation_sources": note["conversation_sources"],
            "sources": result,
        }


class ReaderServer(socketserver.UnixStreamServer):
    # Queue short bursts from multiple clients. One worker owns the model and generation cache.
    request_queue_size = 32


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(4)
        try:
            data = self.rfile.readline(MAX_REQUEST + 1)
            if not data:
                return
            if not data.endswith(b"\n") or len(data) > MAX_REQUEST:
                raise ValueError("Invalid request")
            request = json.loads(data)
            if not isinstance(request, dict):
                raise ValueError("Invalid request")
            reply = self.server.reader.retrieve(request)
        except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
            reply = {"error": "Publishing or unavailable"}
        self.wfile.write(json.dumps(reply, ensure_ascii=False).encode() + b"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args()
    encoder = None
    if args.model_dir:
        from semantic_retrieval import SemanticIndex

        try:
            encoder = SemanticIndex(args.model_dir)
        except Exception:
            logging.exception("Offline encoder failed to load. Serving lexical retrieval.")
    args.socket.unlink(missing_ok=True)
    with ReaderServer(str(args.socket), Handler) as server:
        args.socket.chmod(0o660)
        server.reader = Reader(args.root, args.policy, encoder)
        server.serve_forever()
