"""Read-only Mnemos export adapter. No network, credentials, or implicit grants."""

from __future__ import annotations
import base64
import hashlib
import re
import stat
import os
from pathlib import Path, PurePosixPath
import sqlite3
from contextlib import closing
from note_identity import make_note_identity

MAX_DOC_BYTES = 2_000_000
MAX_LAB_ATTACHMENT_BYTES = 2_000_000
ATTACHMENT_ID = re.compile(r"[a-f0-9]{32}\Z")


class Denied(Exception):
    pass


class Unavailable(Exception):
    pass


class ReadOnlyWiki:
    def __init__(
        self,
        db: Path,
        vault: Path,
        grants,
        effective_text=None,
        metadata_resolver=None,
        *,
        file_grants=None,
        source_resolver=None,
    ):
        self.db = Path(db).resolve()
        self.vault = Path(vault).resolve()
        self.grants = grants
        # Optional trusted canonical resolver; called only after authorization.
        self.effective_text = effective_text
        self.metadata_resolver = metadata_resolver
        self.file_grants = file_grants or {}
        self.source_resolver = source_resolver

    def _allowed(self, principal: str) -> frozenset[str]:
        allowed = self._grant_set(self.grants, principal)
        if not allowed:
            raise Denied("not available")
        return allowed

    @staticmethod
    def _grant_set(provider, principal):
        result = provider(principal) if callable(provider) else provider.get(principal, ())
        return frozenset(result or ())

    def _require_document(self, principal, ident):
        if ident not in self._allowed(principal):
            raise Denied("not available")

    def _connect(self):
        if not self.db.is_file():
            raise Unavailable("index unavailable")
        conn = sqlite3.connect(self.db.as_uri() + "?mode=ro", uri=True, timeout=2)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn

    def _read(self, relative: str) -> str:
        path = PurePosixPath(relative)
        if path.is_absolute() or not path.parts or any(p in (".", "..") for p in path.parts):
            raise Denied("not available")
        # Refuse symlinks at every component, including a replaced final file.
        rootfd = os.open(self.vault, os.O_RDONLY | os.O_DIRECTORY)
        fd = rootfd
        try:
            for i, part in enumerate(path.parts):
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if i < len(path.parts) - 1:
                    flags |= os.O_DIRECTORY
                nextfd = os.open(part, flags, dir_fd=fd)
                if fd != rootfd:
                    os.close(fd)
                fd = nextfd
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_DOC_BYTES:
                raise Denied("not available")
            chunks = []
            remaining = MAX_DOC_BYTES + 1
            while remaining:
                b = os.read(fd, min(65536, remaining))
                if not b:
                    break
                chunks.append(b)
                remaining -= len(b)
            data = b"".join(chunks)
            if len(data) > MAX_DOC_BYTES:
                raise Denied("not available")
            return data.decode("utf-8", errors="strict")
        except (OSError, UnicodeError):
            raise Denied("not available") from None
        finally:
            if fd != rootfd:
                os.close(fd)
            os.close(rootfd)

    def _document_data(self, principal, document_id):
        self._require_document(principal, document_id)
        with closing(self._connect()) as db:
            columns = {entry[1] for entry in db.execute("PRAGMA table_info(notes)")}
            note_type = "type" if "type" in columns else "NULL AS type"
            row = db.execute(
                f"SELECT id,path,title,updated,{note_type} FROM notes WHERE id=?", (document_id,)
            ).fetchone()
        if row is None:
            raise Denied("not available")
        if row["path"] != row["id"] + ".md":
            raise Denied("not available")
        rel = PurePosixPath(row["path"])
        if rel.is_absolute() or not rel.parts or any(p in (".", "..") for p in rel.parts):
            raise Denied("not available")
        target = self.vault.joinpath(*rel.parts)
        if self.effective_text is not None and not target.exists() and not target.is_symlink():
            # An owner overlay can preserve an authorized note whose generated
            # source disappeared. The trusted resolver performs containment checks.
            content = self.effective_text(row["id"], None)
        else:
            content = self._read(row["path"])
            if self.effective_text is not None:
                content = self.effective_text(row["id"], content)
        if not isinstance(content, str):
            raise Unavailable("document unavailable")
        return row, content

    def document(
        self,
        principal: str,
        document_id: str,
        revision: str | None = None,
        cursor: int = 0,
        limit: int = 4000,
    ) -> dict:
        if (
            type(cursor) is not int
            or cursor < 0
            or type(limit) is not int
            or not 1 <= limit <= 12000
        ):
            raise ValueError("invalid bounds")
        row, content = self._document_data(principal, document_id)
        rev = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if revision is not None and revision != rev:
            raise Denied("not available")
        if cursor > len(content):
            raise ValueError("invalid bounds")
        end = min(len(content), cursor + limit)
        result = {
            "id": row["id"],
            "title": row["title"],
            "updated": row["updated"],
            "revision": rev,
            "text": content[cursor:end],
            "offset": cursor,
            "next_cursor": end if end < len(content) else None,
        }
        metadata = None
        if self.metadata_resolver is not None:
            metadata = self.metadata_resolver(row["id"])
            if (
                not isinstance(metadata, dict)
                or not {"space_id", "space_name"} <= set(metadata)
                or set(metadata) - {"space_id", "space_name", "created_at"}
                or not all(isinstance(v, str) for v in metadata.values())
            ):
                raise Unavailable("metadata unavailable")
            result["space"] = metadata
        model = make_note_identity(row["id"], row["type"], rev, row["updated"], space=metadata)
        result.update({key: model[key] for key in ("web_id", "type", "origin")})
        result["note_model"] = model
        self._require_document(principal, document_id)
        return result

    def sources(self, principal, document_id):
        document = self.document(principal, document_id, limit=1)
        source_rows = []
        allowed = self._allowed(principal)
        if self.source_resolver:
            for ident in dict.fromkeys(self.source_resolver(document_id) or ()):
                if ident == document_id or ident not in allowed:
                    continue
                try:
                    source = self.document(principal, ident, limit=1)
                except Denied:
                    continue
                source_rows.append(
                    {
                        key: source[key]
                        for key in ("id", "web_id", "title", "revision", "type", "origin")
                    }
                )
        self._require_document(principal, document_id)
        current = self._allowed(principal)
        return {
            "id": document_id,
            "web_id": document["web_id"],
            "revision": document["revision"],
            "sources": [row for row in source_rows if row["id"] in current],
        }

    def _require_attachment(self, principal, document_id, attachment_id):
        self._require_document(principal, document_id)
        if (document_id, attachment_id) not in self._grant_set(self.file_grants, principal):
            raise Denied("not available")

    def attachment(
        self, principal, document_id, attachment_id, revision=None, cursor=0, limit=16384
    ):
        if not isinstance(attachment_id, str) or not ATTACHMENT_ID.fullmatch(attachment_id):
            raise Denied("not available")
        if (
            type(cursor) is not int
            or cursor < 0
            or type(limit) is not int
            or not 1 <= limit <= 65536
        ):
            raise ValueError("invalid bounds")
        self._require_attachment(principal, document_id, attachment_id)
        _, note = self._document_data(principal, document_id)
        if not re.search(r"/wiki-editor/api/files/" + attachment_id + r"(?![0-9a-zA-Z])", note):
            raise Denied("not available")
        rootfd = directory = filefd = None
        try:
            rootfd = os.open(self.vault, os.O_RDONLY | os.O_DIRECTORY)
            directory = os.open(
                "attachments", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=rootfd
            )
            filefd = os.open(
                attachment_id + ".blob",
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                dir_fd=directory,
            )
            info = os.fstat(filefd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_LAB_ATTACHMENT_BYTES:
                raise Denied("not available")
            with os.fdopen(os.dup(filefd), "rb") as stream:
                data = stream.read(MAX_LAB_ATTACHMENT_BYTES + 1)
            if len(data) != info.st_size or len(data) > MAX_LAB_ATTACHMENT_BYTES:
                raise Denied("not available")
        except OSError:
            raise Denied("not available") from None
        finally:
            for fd in (filefd, directory, rootfd):
                if fd is not None:
                    os.close(fd)
        actual = hashlib.sha256(data).hexdigest()
        if revision is not None and revision != actual:
            raise Denied("not available")
        if cursor > len(data):
            raise ValueError("invalid bounds")
        end = min(len(data), cursor + limit)
        self._require_attachment(principal, document_id, attachment_id)
        return {
            "id": attachment_id,
            "document_id": document_id,
            "revision": actual,
            "size": len(data),
            "offset": cursor,
            "next_cursor": end if end < len(data) else None,
            "content_base64": base64.b64encode(data[cursor:end]).decode("ascii"),
        }

    def spaces(self, principal: str) -> dict:
        allowed = self._allowed(principal)
        if self.metadata_resolver is None:
            raise Unavailable("organization unavailable")
        if len(allowed) > 1000:
            raise ValueError("grant limit exceeded")
        records = []
        for ident in sorted(allowed):
            try:
                doc = self.document(principal, ident, limit=1)
            except Denied:
                continue
            space = doc.get("space")
            if space:
                records.append((ident, space["space_id"], space["space_name"]))
        current = self._allowed(principal)
        counts = {}
        for ident, space_id, name in records:
            if ident in current:
                key = (space_id, name)
                counts[key] = counts.get(key, 0) + 1
        return {
            "spaces": [
                {"id": k[0], "name": k[1], "documents": v}
                for k, v in sorted(counts.items(), key=lambda x: x[0][1].casefold())
            ]
        }

    def recent(self, principal: str, limit: int = 10) -> dict:
        allowed = self._allowed(principal)
        if self.metadata_resolver is None:
            raise Unavailable("organization unavailable")
        if type(limit) is not int or not 1 <= limit <= 20 or len(allowed) > 1000:
            raise ValueError("invalid bounds")
        results = []
        for ident in sorted(allowed):
            try:
                doc = self.document(principal, ident, limit=1)
            except Denied:
                continue
            if doc.get("space", {}).get("created_at"):
                results.append({"id": doc["id"], "title": doc["title"], "space": doc["space"]})
        results.sort(key=lambda d: d["space"]["created_at"], reverse=True)
        current = self._allowed(principal)
        return {"results": [row for row in results if row["id"] in current][:limit]}

    def search(self, principal: str, query: str, limit: int = 5) -> dict:
        allowed = self._allowed(principal)
        if (
            not isinstance(query, str)
            or not 1 <= len(query.strip()) <= 200
            or type(limit) is not int
            or not 1 <= limit <= 20
        ):
            raise ValueError("invalid query")
        # Treat query as text, never as FTS syntax. Limit candidates to explicit document grants.
        words = query.strip().split()
        if len(words) > 12:
            raise ValueError("invalid query")
        expr = " AND ".join('"' + w.replace('"', '""') + '"' for w in words)
        ids = sorted(allowed)
        if len(ids) > 1000:
            raise ValueError("grant limit exceeded")
        placeholders = ",".join("?" for _ in ids)
        sql = (
            "SELECT n.id FROM notes_fts f JOIN notes n ON n.id=f.id "
            "WHERE notes_fts MATCH ? AND n.id IN (" + placeholders + ") "
            "ORDER BY bm25(notes_fts), n.id LIMIT ?"
        )
        try:
            with closing(self._connect()) as db:
                rows = db.execute(sql, [expr, *ids, limit]).fetchall()
        except sqlite3.Error:
            raise Unavailable("search unavailable") from None
        results = []
        for row in rows:
            doc = self.document(principal, row["id"], limit=600)
            results.append(
                {
                    k: doc[k]
                    for k in (
                        "id",
                        "web_id",
                        "title",
                        "updated",
                        "revision",
                        "type",
                        "origin",
                        "text",
                        "space",
                        "note_model",
                    )
                    if k in doc
                }
            )
        still_allowed = self._allowed(principal)
        return {
            "results": [result for result in results if result["id"] in still_allowed],
            "fts_available": True,
            "vector_available": False,
            "notice": "FTS only; text is an exact prefix of the current document.",
        }
