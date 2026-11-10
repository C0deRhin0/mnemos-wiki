"""Owner-only local editor backend. Loopback by default. Owner mode requires a trusted proxy.

This module must only listen on loopback and must never be exposed except through
an explicitly configured reverse proxy that overwrites X-Mnemos-Client.
"""

from __future__ import annotations
import settings
import argparse, contextlib, datetime, fcntl, hashlib, ipaddress, json, os, pathlib, re, socket, sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit
from access import AccessDenied, owner_verified, allow_mutation
from owner_store import OwnerNotes, Conflict, Invalid
from attachments import (
    Attachments,
    MAX_STREAM_FILE,
    save_stream,
    open_stream,
    inventory,
    delete_unreferenced,
    recent_files,
)
from workspaces import Workspaces
from space_tree import (
    canonical_target,
    is_charter,
    legacy_guide_section,
    location,
    note_icon,
    note_in_trash,
    note_lock,
)
from live_graph import build_live_graph
from note_identity import (
    editable_shared,
    checkpoint_page,
    current_checkpoint,
    make_note_identity,
    CATEGORIES,
    category_for,
    verified_sources,
    session_reference,
)
from note_context import get_context
from workspace_search import excerpt, search_compiled
from wiki_code_format import display_markdown
from generated_review import (
    GeneratedReviews,
    Conflict as ReviewConflict,
    Invalid as ReviewInvalid,
    sha,
)

HERE = pathlib.Path(__file__).resolve().parent
HEX = re.compile(r"[0-9a-f]{32}\Z")
MAX_REQUEST = 46_000_000
MAX_NOTE_REQUEST = 512_000


class ProtectedNote(Exception):
    pass


class WikiBusy(Conflict):
    pass


def split_note(text):
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end >= 0:
            return text[: end + 5], text[end + 5 :].lstrip("\n")
    return "", text


def build_generated_overlay(prefix, body):
    """Preserve source provenance and make the owner edit explicit in metadata."""
    title = next(
        (
            line[2:].strip()
            for line in body.splitlines()
            if line.startswith("# ") and line[2:].strip()
        ),
        None,
    )
    if title and len(title) > 120:
        raise Invalid("invalid title")
    if not prefix:
        prefix = "---\ntype: note\ntags: []\nsources: []\nconfidence: medium\n---\n"
    lines = prefix.splitlines()
    if not lines or lines[0] != "---" or lines[-1] != "---":
        raise Invalid("invalid frontmatter")
    fields = {"owner_edited": "true", "updated": datetime.date.today().isoformat()}
    if title:
        fields["title"] = json.dumps(title, ensure_ascii=False)
    for name, value in fields.items():
        matches = [i for i, line in enumerate(lines[1:-1], 1) if line.startswith(name + ":")]
        if len(matches) > 1:
            raise Invalid("invalid frontmatter")
        if matches:
            lines[matches[0]] = name + ": " + value
        else:
            lines.insert(len(lines) - 1, name + ": " + value)
    return "\n".join(lines) + "\n\n" + body.rstrip() + "\n"


def safe_file(vault, relative):
    p = pathlib.PurePosixPath(relative)
    if (
        p.is_absolute()
        or not p.parts
        or any(x in (".", "..") for x in p.parts)
        or p.suffix != ".md"
    ):
        raise Invalid("unavailable")
    for i in range(1, len(p.parts) + 1):
        if vault.joinpath(*p.parts[:i]).is_symlink():
            raise Invalid("unavailable")
    path = vault.joinpath(*p.parts)
    if not path.is_file():
        raise Invalid("unavailable")
    return path


def read_text_safe(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        raw = f.read(500_001)
    if len(raw) > 500_000:
        raise Invalid("unavailable")
    return raw.decode("utf-8")


class Editor:
    def __init__(self, root, owner_id):
        self.root = pathlib.Path(root).resolve()
        self.vault = self.root / "vault"
        self.runtime = self.root / "runtime"
        self.owner_id = owner_id
        self.notes = OwnerNotes(self.vault, self.runtime / "owner-editor")
        self.reviews = GeneratedReviews(self.runtime / "editor-overlays")
        self.attachments = Attachments(self.vault)
        self.workspaces = Workspaces(self.runtime)

    def _db(self):
        p = self.root / "site-data/wiki-search.sqlite"
        if not p.is_file():
            raise Invalid("index unavailable")
        db = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True, timeout=3)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        return db

    def generated(self, doc_id):
        if not doc_id.startswith("generated:") or len(doc_id) > 512:
            raise Invalid("unavailable")
        ident = doc_id[len("generated:") :]
        with contextlib.closing(self._db()) as db:
            row = db.execute("SELECT id,path,title FROM notes WHERE id=?", (ident,)).fetchone()
        if not row or row["path"].startswith(("owner/", "_meta/")):
            raise Invalid("unavailable")
        source = read_text_safe(safe_file(self.vault, row["path"]))
        return dict(row), source

    @contextlib.contextmanager
    def rebuild_lock(self):
        path = self.runtime / "rebuild-on-change.lock"
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WikiBusy("Wiki is refreshing.")
            yield
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def owner_mutation_lock(self):
        # Serializes reference changes with attachment removal, independently of publication.
        self.notes.state.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            self.notes.state / "mutation.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def publication(self, ident):
        if not ident.startswith("owner:") or not HEX.fullmatch(ident[6:]):
            raise Invalid("Invalid owner note.")
        saved = self.notes.get(ident[6:])["revision"]
        marker = self.root / "dist/current/publication.json"
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        published = data.get("owner_revisions", {}).get(ident[6:])
        return {
            "saved_revision": saved,
            "published_revision": published,
            "published_at": data.get("published_at"),
        }

    def listing(self):
        with contextlib.closing(self._db()) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(notes)")}
            optional = [
                name if name in columns else f"NULL AS {name}"
                for name in ("type", "updated", "tags_json", "summary")
            ]
            rows = db.execute(
                f"SELECT id,title,path,{','.join(optional)} FROM notes WHERE substr(path, 1, 6) NOT IN (?, ?) ORDER BY title",
                ("_meta/", "owner/"),
            ).fetchall()
        out = [
            {
                "id": "generated:" + r["id"],
                "title": r["title"],
                "read_only": not (
                    canonical_target(r["id"])
                    or editable_shared(r["id"])
                    and os.access(self.vault / r["path"], os.R_OK)
                ),
                "type": r["type"],
                "updated": r["updated"],
                "preview": excerpt(r["summary"] or "", (), 110),
                "tags": json.loads(r["tags_json"]) if r["tags_json"] else [],
            }
            for r in rows
            if not legacy_guide_section(r["id"])
        ]
        for item in out:
            if item["id"].startswith("generated:sessions/"):
                ident = item["id"][10:]
                try:
                    source = read_text_safe(safe_file(self.vault, ident + ".md"))
                    head = source.partition("\n---\n")[0]
                    meta = dict(
                        re.findall(r"(?m)^(source_session_id|source_profile): ([\w.-]+)$", head)
                    )
                except (Invalid, OSError):
                    meta = {}
                ref = session_reference(ident, item["title"], meta)
                item["conversations"] = [(ref["conversation_id"], "hermes", item["title"])]
        by_id = {item["id"]: item for item in out}
        for record in self.reviews.records():
            ident = record["document_id"]
            if not ident.startswith("generated:"):
                continue
            if ident not in by_id:
                out.append(
                    {"id": ident, "title": "Saved edit · source unavailable", "review": True}
                )
            else:
                try:
                    _, source = self.generated(ident)
                    overlay = self.reviews.inspect(ident, source)
                    by_id[ident]["review"] = overlay["state"] == "review_needed"
                    refs = verified_sources(self.runtime, ident[10:], overlay.get("owner_text", ""))
                    by_id[ident]["conversations"] = list(
                        {
                            r["conversation_id"]: (r["conversation_id"], r["provider"], r["title"])
                            for r in refs
                        }.values()
                    )
                except (OSError, Invalid, ValueError):
                    by_id[ident]["review"] = True
        directory = self.vault / "owner"
        if directory.is_dir() and not directory.is_symlink():
            for p in directory.glob("*.md"):
                if HEX.fullmatch(p.stem):
                    try:
                        n = self.notes.get(p.stem)
                    except Invalid:
                        if not p.exists() and not p.is_symlink():
                            continue
                        raise
                    lines = n["markdown"].splitlines()
                    title = next(
                        (line[2:].strip() for line in lines if line.startswith("# ")), "Untitled"
                    )
                    preview = excerpt(
                        "\n".join(line for line in lines if line.strip() != "# " + title), (), 110
                    )
                    refs = verified_sources(self.runtime, "owner/" + p.stem, n["markdown"])
                    snapshot = current_checkpoint(
                        self.runtime, "owner/" + p.stem, n["markdown"], refs
                    )
                    out.append(
                        {
                            "id": "owner:" + p.stem,
                            "title": title,
                            "preview": preview,
                            "created_at": n.get("created_at"),
                            "updated": n.get("updated"),
                            "type": "note",
                            "tags": [],
                            "category": category_for("owner:" + p.stem, n["markdown"], {}),
                            "checkpoint": snapshot,
                            "conversations": list(
                                {
                                    r["conversation_id"]: (
                                        r["conversation_id"],
                                        r["provider"],
                                        r["title"],
                                    )
                                    for r in refs
                                }.values()
                            ),
                        }
                    )
        state = self.workspaces.catalog()
        out = [item for item in out if not note_in_trash(item["id"], state)]
        for item in out:
            item["workspace"] = location(item["id"], state)
            item["placement"] = make_note_identity(
                item["id"].removeprefix("generated:")
                if item["id"].startswith("generated:")
                else "owner/" + item["id"][6:],
                item.get("type"),
                None,
                None,
                organization=state,
            )["space"]
            item["assigned_workspace"] = state["assignments"].get(item["id"])
            item["lock"] = note_lock(item["id"], state)
            item["protected"] = item["lock"] == "system"
            item["icon"] = note_icon(item["id"], state)
            item["movable"] = not item["lock"] and not is_charter(item["id"])
            if item["lock"]:
                item["read_only"] = True
            if item["id"] == "generated:index":
                item["title"] = "Mnemos"
            label = state.get("labels", {}).get(item["id"], {})
            item["category"] = (
                label.get("category") or item.get("category") or category_for(item["id"], "", state)
            )
            item["category_override"] = label.get("category", "")
            item["aliases"] = label.get("aliases", [])
            item["tags"] = list(dict.fromkeys([*item.get("tags", []), *label.get("tags", [])]))
            item["personal_tags"] = label.get("tags", [])
        return {
            "categories": CATEGORIES,
            "notes": sorted(out, key=lambda x: x["title"].casefold()),
            "spaces": self.workspaces.public(state),
            "pinned": state.get("pinned", []),
            "descriptions": state.get("descriptions", {}),
        }

    def search(self, params):
        query = params.get("q", [""])[0].strip()
        space = params.get("space", [""])[0]
        kind = params.get("type", [""])[0]
        source = params.get("source", [""])[0]
        if len(query) > 160 or len(kind) > 80 or source not in ("", "owner", "generated"):
            raise Invalid("Invalid search filters.")
        state = self.workspaces.catalog()
        spaces = {row["id"]: row["path"] for row in self.workspaces.public(state)}
        if space and space not in spaces:
            raise Invalid("The selected space is unavailable.")

        def owner_notes():
            for path in (self.vault / "owner").glob("*.md"):
                if not HEX.fullmatch(path.stem):
                    continue
                try:
                    note = self.notes.get(path.stem)
                except Invalid:
                    if not path.exists() and not path.is_symlink():
                        continue
                    raise
                body = note["markdown"]
                title = next(
                    (
                        line[2:].strip()
                        for line in body.splitlines()
                        if line.startswith("# ") and line[2:].strip()
                    ),
                    "Untitled",
                )
                yield "owner:" + path.stem, title, body

        with contextlib.closing(self._db()) as db:
            types = sorted(
                {
                    "note",
                    *(
                        row[0] or "note"
                        for row in db.execute(
                            "SELECT DISTINCT type FROM notes WHERE substr(path, 1, 6) NOT IN ('owner/', '_meta/')"
                        )
                    ),
                }
            )
            results = search_compiled(
                db,
                query,
                state["assignments"],
                owner_notes(),
                space=space,
                kind=kind,
                source=source,
                labels=state.get("labels", {}),
                organization=state,
            )
        return {"results": results, "spaces": spaces, "types": types}

    def get(self, ident):
        if not isinstance(ident, str) or len(ident) > 512:
            raise Invalid("unavailable")
        state = self.workspaces.catalog()
        if ident.startswith("generated:"):
            if ident == "generated:documents/operator-todo-index":
                return {"id": "generated:index", "redirect_space": "horizon/todo"}
            target = state.get("legacy_note_redirects", {}).get(ident[10:])
            if target and re.fullmatch(r"owner/[a-f0-9]{32}", target):
                ident = "owner:" + target[6:]
            elif (
                ident == "generated:documents/project-portfolio"
                or target == "documents/project-portfolio"
                or state.get("legacy_note_redirects")
                and ident
                in ("generated:projects/idea-inbox/index", "generated:projects/blueprints/index")
            ):
                return {"id": "generated:index", "redirect_space": "horizon/projects"}
        if note_in_trash(ident, state):
            raise Invalid("This note is in trash.")
        result = self._get(ident)
        markdown = result.get("markdown")
        if isinstance(markdown, str):
            note_id = (
                "owner/" + ident[6:]
                if ident.startswith("owner:")
                else ident.removeprefix("generated:")
            )
            formatted = display_markdown(
                self.runtime,
                note_id,
                result.get("revision"),
                markdown,
                result.get("note_model", {}).get("type"),
            )
            if formatted != markdown:
                result["display_markdown"] = formatted
        result["lock"] = note_lock(ident, state)
        result["icon"] = note_icon(ident, state)
        if result["lock"]:
            result["read_only"] = True
            result["read_only_reason"] = (
                "Managed by Generated and its backend."
                if result["lock"] == "system"
                else "This note is locked."
            )
        return result

    def require_mutable(self, ident):
        if ident:
            state = self.workspaces.catalog()
            lock = note_lock(ident, state)
            if lock or note_in_trash(ident, state):
                raise ProtectedNote(
                    "Unlock this note before making changes."
                    if lock == "owner"
                    else "This note is source-managed or in trash."
                )

    def all_note_ids(self):
        with contextlib.closing(self._db()) as db:
            ids = [
                "generated:" + row[0]
                for row in db.execute(
                    "SELECT id FROM notes WHERE path NOT LIKE 'owner/%' AND path NOT LIKE '_meta/%'"
                )
            ]
        ids.extend(
            "owner:" + path.stem
            for path in (self.vault / "owner").glob("*.md")
            if HEX.fullmatch(path.stem) and not path.is_symlink()
        )
        return ids

    def _get(self, ident):
        if not isinstance(ident, str) or len(ident) > 512:
            raise Invalid("unavailable")
        if ident.startswith("owner:"):
            n = self.notes.get(ident[6:])
            model = make_note_identity(
                "owner/" + ident[6:],
                "note",
                n["revision"],
                n.get("updated"),
                organization=self.workspaces.catalog(),
            )
            refs = verified_sources(self.runtime, "owner/" + ident[6:], n["markdown"])
            return {
                **n,
                "id": ident,
                "kind": "owner",
                "note_model": model,
                "conversation_sources": refs,
                "checkpoint": current_checkpoint(
                    self.runtime, "owner/" + ident[6:], n["markdown"], refs
                ),
            }
        indexed = None
        if ident.startswith("generated:"):
            with contextlib.closing(self._db()) as db:
                columns = {entry[1] for entry in db.execute("PRAGMA table_info(notes)")}
                optional = [
                    name if name in columns else f"NULL AS {name}"
                    for name in ("type", "updated", "content_hash")
                ]
                try:
                    row = db.execute(
                        f"SELECT path,body,{','.join(optional)} FROM notes WHERE id=?",
                        (ident[10:],),
                    ).fetchone()
                except sqlite3.OperationalError:
                    row = None
            if row and not row["path"].startswith(("owner/", "_meta/")):
                model = make_note_identity(
                    ident[10:],
                    row["type"],
                    row["content_hash"],
                    row["updated"],
                    organization=self.workspaces.catalog(),
                )
                result = {
                    "id": ident,
                    "kind": "generated",
                    "markdown": row["body"],
                    "revision": row["content_hash"],
                    "note_model": model,
                    "read_only": True,
                    "read_only_reason": "Managed by Generated and its backend. Update the original source; this is the latest indexed view.",
                }
                indexed = result
                path = pathlib.PurePosixPath(row["path"])
                if path.suffix == ".md" and not path.is_absolute() and ".." not in path.parts:
                    published = path.with_suffix(".html")
                    if (self.root / "dist/current/vault" / published).is_file():
                        result["source_url"] = "/vault/" + quote(published.as_posix())
                source_id = canonical_target(ident)
                if source_id:
                    result.update(edit_target=source_id, read_only=False, read_only_reason="")
                    return result
                if not editable_shared(ident) or not (self.vault / path).is_file():
                    return result
        try:
            row, generated = self.generated(ident)
        except (Invalid, OSError):
            if not ident.startswith("generated:"):
                raise
            record = next((r for r in self.reviews.records() if r["document_id"] == ident), None)
            if not record:
                if indexed is not None:
                    return indexed
                raise Invalid("unavailable")
            return {
                "id": ident,
                "kind": "generated",
                "markdown": split_note(record["owner_text"])[1],
                "revision": sha(record["owner_text"]),
                "read_only": True,
                "review": {"state": "source_missing"},
                "read_only_reason": "This backend-managed source is unavailable. Your previously saved version is preserved for reading and copying.",
                "index_status": "Original generated source is unavailable; your saved edit is preserved for copying.",
            }
        state = self.reviews.inspect(ident, generated)
        effective = state.get("owner_text", generated)
        _, body = split_note(effective)
        result = {
            "id": ident,
            "kind": "generated",
            "markdown": body,
            "revision": state.get("owner_revision"),
            "review": state,
            "read_only": True,
            "read_only_reason": "Managed by Generated and its backend. Changes must be made at the source.",
        }
        if editable_shared(ident):
            result.update(
                note_model=make_note_identity(
                    ident[10:],
                    row.get("type"),
                    state.get("owner_revision") or state.get("generated_revision"),
                    None,
                    organization=self.workspaces.catalog(),
                ),
                read_only=False,
                read_only_reason="",
                conversation_sources=verified_sources(self.runtime, ident[10:], body),
            )
        if state["state"] == "review_needed":
            result["review"] = {
                **state,
                "base_text": split_note(state["base_text"])[1],
                "generated_text": split_note(state["generated_text"])[1],
            }
        return result

    def validate_attachments(self, body):
        for attachment_id in set(
            re.findall(r"/wiki-editor/api/files/([a-f0-9]{32})(?![a-f0-9])", body)
        ):
            try:
                _, stream = open_stream(self.attachments, attachment_id)
                stream.close()
            except (Invalid, OSError) as error:
                raise Invalid("Restore requires an attachment that is unavailable.") from error

    def save(self, data):
        if set(data) - {
            "id",
            "kind",
            "markdown",
            "revision",
            "expected_generated_revision",
            "reviewed_generated_revision",
            "space",
        }:
            raise Invalid("invalid request")
        ident = data.get("id")
        kind = data.get("kind")
        body = data.get("markdown")
        rev = data.get("revision")
        if ident is not None and (not isinstance(ident, str) or len(ident) > 512):
            raise Invalid("invalid request")
        for field in ("revision", "expected_generated_revision", "reviewed_generated_revision"):
            value = data.get(field)
            if value is not None and (
                not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
            ):
                raise Invalid("invalid request")
        if (
            not isinstance(body, str)
            or not body.strip()
            or len(body) > 100_000
            or "\x00" in body
            or body.startswith("---\n")
        ):
            raise Invalid("invalid note content")
        if kind == "generated":
            if not ident or not ident.startswith("generated:") or not editable_shared(ident):
                raise ProtectedNote("Backend-managed notes are read-only.")
            if not data.get("expected_generated_revision"):
                raise Conflict("Refresh the generated note first")
            with self.rebuild_lock(), self.owner_mutation_lock():
                self.require_mutable(ident)
                _, original = self.generated(ident)
                prefix, _ = split_note(original)
                self.validate_attachments(body)
                self.reviews.save(
                    ident,
                    original,
                    build_generated_overlay(prefix, body),
                    rev,
                    data.get("reviewed_generated_revision"),
                    data["expected_generated_revision"],
                )
            return self.get(ident)
        if kind != "owner" or (ident is not None and not ident.startswith("owner:")):
            raise Invalid("unavailable")
        space = data.get("space")
        if ident and space is not None:
            raise Invalid("use the space control to move an existing note")
        with self.owner_mutation_lock():
            self.require_mutable(ident)
            # A concurrent removal may have completed before this request reached us.
            # Existing dangling links may be edited, but do not persist new dangling links.
            pattern = r"/wiki-editor/api/files/([a-f0-9]{32})(?![a-f0-9])"
            references = set(re.findall(pattern, body))
            if references and ident:
                previous = self.notes.get(ident[6:])
                references -= set(re.findall(pattern, previous["markdown"]))
            for attachment_id in references:
                _, stream = open_stream(self.attachments, attachment_id)
                stream.close()
            result = (
                self.workspaces.create_note(self.notes, body, space)
                if not ident and space
                else self.notes.save(ident[6:] if ident else None, body, rev)
            )
        return {
            "id": "owner:" + result["id"],
            "kind": "owner",
            "revision": result["revision"],
            "index_status": "Saved to the vault. Publication pending.",
        }


class Handler(BaseHTTPRequestHandler):
    server_version = "MnemosWikiEditor"
    sys_version = ""

    def log_message(self, *args):
        pass

    def _send(self, status, obj, content_type="application/json"):
        raw = (
            json.dumps(obj, ensure_ascii=False).encode()
            if content_type == "application/json"
            else obj
        )
        self.send_response(status)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Cross-Origin-Resource-Policy",
            "cross-origin"
            if urlsplit(self.path).path
            in ("/assets/vendor/mermaid-11.17.2.min.js", "/assets/wiki-diagram-frame.js")
            else "same-origin",
        )
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _authorize(self):
        if not ipaddress.ip_address(self.client_address[0]).is_loopback:
            raise AccessDenied()
        if self.headers.get("Host", "").lower() not in (urlsplit(settings.ORIGIN).netloc,):
            raise AccessDenied()
        if not self.server.editor.owner_id:
            if self.headers.get("Sec-Fetch-Site") == "cross-site" and not urlsplit(
                self.path
            ).path in ("/assets/vendor/mermaid-11.17.2.min.js", "/assets/wiki-diagram-frame.js"):
                raise AccessDenied()
            return
        clients = self.headers.get_all("X-Mnemos-Client", [])
        if len(clients) != 1:
            raise AccessDenied()
        owner_verified(clients[0], self.server.editor.owner_id)

    def _proposal_request(self, operation, arguments):
        try:
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(30)
                conn.connect(str(settings.ROOT / "runtime/write.sock"))
                conn.sendall(
                    json.dumps({"operation": operation, "arguments": arguments}).encode() + b"\n"
                )
                with conn.makefile("rb") as stream:
                    payload = stream.readline(1_048_577)
                if len(payload) > 1_048_576 or not payload.endswith(b"\n"):
                    raise OSError("Incomplete writer response")
                result = json.loads(payload)
        except OSError:
            return self._send(
                503,
                {"error": "The proposal service is unavailable. Check its status before retrying."},
            )
        return self._send(409 if "error" in result else 200, result)

    def do_GET(self):
        try:
            self._authorize()
            url = urlsplit(self.path)
            path = url.path
            if path in ("/", "/index.html") and parse_qs(url.query).get("view") == ["graph"]:
                return self._send(
                    200,
                    (self.server.editor.root / "dist/current/index.html").read_bytes(),
                    "text/html; charset=utf-8",
                )
            if path in ("/", "/index.html", "/wiki-editor"):
                path = "/wiki-editor/"
            if path.startswith(("/assets/", "/vault/")):
                import mimetypes

                base = (self.server.editor.root / "dist/current").resolve()
                resource = (base / path[1:]).resolve()
                if (
                    not resource.is_relative_to(base / path.split("/")[1])
                    or not resource.is_file()
                    or resource.suffix not in (".js", ".css", ".json", ".html")
                ):
                    return self._send(404, {"error": "Not found."})
                return self._send(200, resource.read_bytes(), mimetypes.guess_type(resource)[0])
            if path == "/wiki-editor/api/proposals":
                params = parse_qs(url.query)
                ident = params.get("id", [""])[0]
                if ident:
                    return self._proposal_request("detail", {"proposal_id": ident})
                before = params.get("before", [None])[0]
                return self._proposal_request(
                    "history",
                    {
                        "state": params.get("state", [""])[0],
                        "before": int(before) if before else None,
                    },
                )
            if path.startswith("/wiki-editor/api/files/"):
                meta, stream = open_stream(self.server.editor.attachments, path.rsplit("/", 1)[-1])
                self.send_response(200)
                self.send_header("Content-Type", meta["mime"])
                self.send_header("Content-Length", str(meta["size"]))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Cache-Control", "private, no-store")
                self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
                self.send_header(
                    "Content-Disposition",
                    ("inline" if meta["mime"].startswith("image/") else "attachment")
                    + "; filename*=UTF-8''"
                    + __import__("urllib.parse", fromlist=["quote"]).quote(meta["name"], safe=""),
                )
                self.end_headers()
                with stream:
                    if self.command != "HEAD":
                        while chunk := stream.read(1024 * 1024):
                            self.wfile.write(chunk)
                return
            if path == "/wiki-editor/api/ideas":
                return self._send(
                    410, {"error": "Project ideas and blueprints now live in Horizon / Projects."}
                )
            if path == "/wiki-editor/api/recent":
                return self._send(200, {"files": recent_files(self.server.editor.attachments)})
            if path == "/wiki-editor/api/trash":
                editor = self.server.editor
                spaces = editor.workspaces.read().get("space_trash", {})
                return self._send(
                    200,
                    {
                        "entries": editor.notes.trash(),
                        "spaces": [
                            {"id": ident, "name": name}
                            for ident, name in sorted(
                                spaces.items(), key=lambda item: item[1].casefold()
                            )
                        ],
                    },
                )
            if path == "/wiki-editor/api/history":
                params = parse_qs(url.query, max_num_fields=2)
                ident = params.get("id", [""])[0]
                revision = params.get("revision", [""])[0]
                if not ident.startswith("owner:"):
                    raise AccessDenied()
                store = self.server.editor.notes
                if revision:
                    return self._send(
                        200, {"markdown": store.revision(ident[6:], revision), "revision": revision}
                    )
                return self._send(200, {"versions": store.history(ident[6:])})
            if path == "/wiki-editor/api/conversation":
                from intake import read_cited_conversation

                params = parse_qs(url.query, max_num_fields=4)
                try:
                    ident = params["id"][0]
                    version = params["version"][0]
                    note = self.server.editor.get(ident)
                    if not any(
                        ref.get("version") == version
                        for ref in note.get("conversation_sources", [])
                    ):
                        raise ValueError("Unavailable")
                    if note.get("checkpoint") and note["checkpoint"]["version"] == version:
                        if note["checkpoint"].get("content_policy") == "reviewed-claims":
                            raise ValueError("The Wiki exposes reviewed evidence only")
                        page = checkpoint_page(
                            self.server.editor.runtime,
                            "owner/" + ident[6:],
                            version,
                            int(params.get("start", ["0"])[0]),
                            int(params.get("offset", ["0"])[0]),
                        )
                        return self._send(200, page)
                    result = read_cited_conversation(
                        self.server.editor.root / "runtime/continuity-private/evidence.sqlite",
                        ("owner/" + ident[6:] if ident.startswith("owner:") else ident[10:]),
                        version,
                        int(params.get("start", ["0"])[0]),
                        int(params.get("offset", ["0"])[0]),
                    )
                except (KeyError, ValueError, OSError, sqlite3.Error, Invalid):
                    return self._send(404, {"error": "Conversation source unavailable."})
                return self._send(200, result)
            if path == "/wiki-editor/api/context":
                ident = parse_qs(url.query, max_num_fields=2).get("id", [""])[0]
                return self._send(200, get_context(self.server.editor, ident))
            if path == "/wiki-editor/api/publication":
                ident = parse_qs(url.query, max_num_fields=2).get("id", [""])[0]
                return self._send(200, self.server.editor.publication(ident))
            if path == "/wiki-editor/api/search":
                try:
                    return self._send(
                        200, self.server.editor.search(parse_qs(url.query, max_num_fields=8))
                    )
                except (Invalid, ValueError):
                    return self._send(400, {"error": "Invalid search query or filters."})
                except sqlite3.Error:
                    return self._send(
                        503, {"error": "Search index is unavailable. Try again shortly."}
                    )
            if path == "/wiki-editor/api/graph":
                raw = json.dumps(build_live_graph(self.server.editor), ensure_ascii=False).encode()
                etag = '"' + hashlib.sha256(raw).hexdigest() + '"'
                supplied = {
                    tag.strip().removeprefix("W/")
                    for tag in self.headers.get("If-None-Match", "").split(",")
                }
                unchanged = etag in supplied or "*" in supplied
                self.send_response(304 if unchanged else 200)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-store")
                if not unchanged:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if not unchanged and self.command != "HEAD":
                    self.wfile.write(raw)
                return
            if path == "/wiki-editor/api/files":
                try:
                    items = inventory(self.server.editor.attachments, self.server.editor.root)
                except (OSError, ValueError, Invalid):
                    return self._send(503, {"error": "File inventory is temporarily unavailable."})
                return self._send(200, {"files": items})
            if path == "/wiki-editor/api/notes":
                return self._send(200, self.server.editor.listing())
            if path.startswith("/wiki-editor/api/notes/"):
                return self._send(
                    200, self.server.editor.get(unquote(path[len("/wiki-editor/api/notes/") :]))
                )
            assets = {
                "/wiki-editor/": ("index.html", "text/html; charset=utf-8"),
                "/wiki-editor/editor.css": ("editor.css", "text/css; charset=utf-8"),
                "/wiki-editor/editor.js": ("editor.js", "text/javascript; charset=utf-8"),
                "/wiki-editor/visual.js": ("visual.js", "text/javascript; charset=utf-8"),
                "/wiki-editor/reader.js": ("reader.js", "text/javascript; charset=utf-8"),
            }
            if path in assets:
                name, ct = assets[path]
                return self._send(200, (HERE.parent / "ui" / name).read_bytes(), ct)
            return self._send(404, {"error": "Not found."})
        except AccessDenied:
            return self._send(403, {"error": "Access denied."})
        except Conflict:
            return self._send(409, {"error": "Wiki is refreshing; try again shortly."})
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", 0) & 255 in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            ):
                return self._send(503, {"error": "The Wiki index is updating. Try again shortly."})
            return self._send(503, {"error": "The Wiki index is temporarily unavailable."})
        except (OSError, ValueError, Invalid, ReviewInvalid, sqlite3.Error):
            return self._send(404, {"error": "Note unavailable."})

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        try:
            self._authorize()
            if self.path == "/wiki-editor/api/upload":
                allow_mutation(
                    self.headers.get("Origin"),
                    "application/json",
                    self.headers.get("X-Mnemos-Editor"),
                )
                if self.headers.get("Content-Type", "").split(";", 1)[
                    0
                ].strip().lower() != "application/octet-stream" or self.headers.get(
                    "Transfer-Encoding"
                ):
                    raise Invalid("invalid upload")
                length = int(self.headers.get("Content-Length", "0"))
                name = unquote(self.headers.get("X-Mnemos-Filename", ""))
                if not 0 < length <= MAX_STREAM_FILE:
                    raise Invalid("invalid upload")
                self.connection.settimeout(120)
                try:
                    result = save_stream(self.server.editor.attachments, name, self.rfile, length)
                except Invalid as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, result)
            allow_mutation(
                self.headers.get("Origin"),
                self.headers.get("Content-Type", ""),
                self.headers.get("X-Mnemos-Editor"),
            )
            if self.path not in (
                "/wiki-editor/api/proposals",
                "/wiki-editor/api/ideas",
                "/wiki-editor/api/notes",
                "/wiki-editor/api/notes/delete",
                "/wiki-editor/api/files",
                "/wiki-editor/api/spaces",
                "/wiki-editor/api/assign",
                "/wiki-editor/api/spaces/rename",
                "/wiki-editor/api/spaces/delete",
                "/wiki-editor/api/files/delete",
                "/wiki-editor/api/spaces/describe",
                "/wiki-editor/api/notes/pin",
                "/wiki-editor/api/history/restore",
                "/wiki-editor/api/trash/restore",
                "/wiki-editor/api/trash/purge",
                "/wiki-editor/api/notes/labels",
                "/wiki-editor/api/spaces/move",
                "/wiki-editor/api/spaces/project-status",
                "/wiki-editor/api/spaces/trash",
                "/wiki-editor/api/spaces/restore",
                "/wiki-editor/api/notes/lock",
                "/wiki-editor/api/icon",
            ):
                return self._send(404, {"error": "Not found."})
            if self.headers.get("Transfer-Encoding"):
                raise Invalid("invalid request")
            length = int(self.headers.get("Content-Length", "0"))
            if (
                not 0
                < length
                <= (MAX_REQUEST if self.path.endswith("/files") else MAX_NOTE_REQUEST)
            ):
                raise Invalid("invalid request")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise Invalid("invalid request")
            editor = self.server.editor
            if self.path == "/wiki-editor/api/proposals":
                operation = data.pop("action", None)
                if operation not in ("commit", "cancel") or not {"proposal_id"} <= set(data) <= (
                    {"proposal_id", "approved_keys"} if operation == "commit" else {"proposal_id"}
                ):
                    raise Invalid("Invalid proposal request.")
                return self._proposal_request(operation, data)
            if self.path.endswith(
                (
                    "/spaces/move",
                    "/spaces/project-status",
                    "/spaces/trash",
                    "/spaces/restore",
                    "/notes/lock",
                    "/icon",
                )
            ):
                try:
                    with editor.owner_mutation_lock():
                        if self.path.endswith("/spaces/move") and set(data) == {"id", "parent"}:
                            editor.workspaces.move_space(data["id"], data["parent"])
                        elif self.path.endswith("/spaces/project-status") and set(data) == {
                            "id",
                            "status",
                            "expected",
                        }:
                            editor.workspaces.set_project_status(
                                data["id"], data["status"], data["expected"]
                            )
                        elif self.path.endswith("/spaces/trash") and set(data) == {"id"}:
                            editor.workspaces.trash_space(data["id"], editor.all_note_ids())
                        elif self.path.endswith("/spaces/restore") and set(data) == {"id"}:
                            editor.workspaces.restore_space(data["id"])
                        elif self.path.endswith("/notes/lock") and set(data) == {"id", "locked"}:
                            editor.get(data["id"])
                            editor.workspaces.set_note_lock(data["id"], data["locked"])
                        elif self.path.endswith("/icon") and set(data) == {"id", "icon", "target"}:
                            if data["target"] == "note":
                                editor.get(data["id"])
                            editor.workspaces.set_icon(data["id"], data["icon"], data["target"])
                        else:
                            raise Invalid("Invalid action.")
                except Invalid as error:
                    return self._send(409, {"error": str(error)})
                except sqlite3.OperationalError:
                    return self._send(
                        503, {"error": "The Wiki index is refreshing. Try this action again."}
                    )
                except (OSError, ValueError, TypeError, KeyError) as error:
                    print(
                        json.dumps(
                            {
                                "event": "wiki_organization_error",
                                "action": self.path,
                                "type": type(error).__name__,
                            }
                        ),
                        flush=True,
                    )
                    return self._send(400, {"error": "The organization update could not be saved."})
                return self._send(200, {"ok": True})
            if self.path.endswith("/ideas"):
                return self._send(
                    410, {"error": "Project ideas and blueprints now live in Horizon / Projects."}
                )
            if self.path.endswith("/history/restore"):
                if (
                    set(data) != {"id", "revision", "expected_revision"}
                    or not isinstance(data["id"], str)
                    or not data["id"].startswith("owner:")
                ):
                    raise AccessDenied()
                body = self.server.editor.notes.revision(data["id"][6:], data["revision"])
                result = self.server.editor.save(
                    {
                        "kind": "owner",
                        "id": data["id"],
                        "markdown": body,
                        "revision": data["expected_revision"],
                    }
                )
                return self._send(200, result)
            if self.path.endswith("/trash/purge"):
                if set(data) != {"keys"}:
                    raise Invalid("Invalid trash selection.")
                with editor.owner_mutation_lock():
                    try:
                        editor.notes.purge_trash(data["keys"])
                    except Invalid as error:
                        return self._send(409, {"error": str(error)})
                return self._send(200, {"ok": True})
            if self.path.endswith("/trash/restore"):
                if set(data) != {"key"}:
                    raise Invalid("Invalid trash entry.")
                with self.server.editor.owner_mutation_lock():
                    try:
                        result = self.server.editor.notes.restore(
                            data["key"], self.server.editor.validate_attachments
                        )
                    except Invalid as error:
                        return self._send(409, {"error": str(error)})
                return self._send(200, result)
            if self.path.endswith("/notes/labels"):
                if set(data) not in (
                    {"id", "aliases", "tags"},
                    {"id", "aliases", "tags", "category"},
                ):
                    raise Invalid("Invalid labels.")
                with editor.owner_mutation_lock():
                    editor.get(data["id"])
                    editor.require_mutable(data["id"])
                    editor.workspaces.set_labels(
                        data["id"], data["aliases"], data["tags"], data.get("category")
                    )
                return self._send(200, {"ok": True})
            if self.path.endswith("/notes/pin"):
                if set(data) != {"id", "pinned"}:
                    raise Invalid("invalid pin")
                if data["pinned"] is True:
                    self.server.editor.get(data["id"])
                self.server.editor.workspaces.pin(data["id"], data["pinned"])
                return self._send(200, {"ok": True})
            if self.path.endswith("/spaces/describe"):
                if set(data) != {"id", "description"}:
                    raise Invalid("invalid space description")
                self.server.editor.workspaces.describe(data["id"], data["description"])
                return self._send(200, {"ok": True})
            if self.path.endswith("/notes/delete"):
                if (
                    set(data) != {"id", "revision"}
                    or not isinstance(data["id"], str)
                    or not data["id"].startswith("owner:")
                ):
                    raise ProtectedNote("Only owner-created notes can be deleted.")
                with self.server.editor.rebuild_lock(), self.server.editor.owner_mutation_lock():
                    editor.require_mutable(data["id"])
                    self.server.editor.notes.delete(data["id"][6:], data["revision"])
                return self._send(200, {"ok": True})
            if self.path.endswith("/files/delete"):
                if set(data) != {"id"}:
                    raise Invalid("invalid attachment")
                try:
                    with (
                        self.server.editor.rebuild_lock(),
                        self.server.editor.owner_mutation_lock(),
                    ):
                        delete_unreferenced(
                            self.server.editor.attachments, self.server.editor.root, data["id"]
                        )
                except Invalid as e:
                    return self._send(409, {"error": str(e)})
                return self._send(200, {"ok": True})
            if self.path.endswith("/spaces/rename"):
                if set(data) != {"id", "name"}:
                    raise Invalid("invalid space")
                self.server.editor.workspaces.rename(data["id"], data["name"])
                return self._send(200, {"ok": True})
            if self.path.endswith("/spaces/delete"):
                if set(data) != {"id"}:
                    raise Invalid("invalid space")
                self.server.editor.workspaces.delete(data["id"])
                return self._send(200, {"ok": True})
            if self.path.endswith("/spaces"):
                if set(data) not in ({"name"}, {"name", "parent"}):
                    raise Invalid("invalid space")
                result = self.server.editor.workspaces.create(data["name"], data.get("parent"))
                return self._send(200, result)
            if self.path.endswith("/assign"):
                if set(data) != {"id", "space"}:
                    raise Invalid("invalid assignment")
                ident = data["id"]
                if not isinstance(ident, str):
                    raise Invalid("invalid note")
                if ident.startswith("owner:"):
                    self.server.editor.notes.get(ident[6:])
                else:
                    if not ident.startswith("generated:"):
                        raise Invalid("invalid note")
                    with contextlib.closing(self.server.editor._db()) as db:
                        row = db.execute(
                            "SELECT path FROM notes WHERE id=?", (ident[10:],)
                        ).fetchone()
                    if not row or row["path"].startswith(("owner/", "_meta/")):
                        raise Invalid("unavailable")
                try:
                    with editor.owner_mutation_lock():
                        editor.workspaces.assign(ident, data["space"])
                except Invalid as error:
                    return self._send(409, {"error": str(error)})
                return self._send(200, {"ok": True})
            if self.path.endswith("/files"):
                if set(data) != {"name", "data"}:
                    raise Invalid("invalid attachment")
                result = self.server.editor.attachments.save(data["name"], data["data"])
                return self._send(200, result)
            result = self.server.editor.save(data)
            print(
                json.dumps(
                    {
                        "event": "editor_save",
                        "document_ref": hashlib.sha256(result["id"].encode()).hexdigest()[:16],
                        "outcome": "saved",
                    }
                ),
                flush=True,
            )
            return self._send(200, result)
        except AccessDenied:
            print(json.dumps({"event": "editor_save", "outcome": "denied"}), flush=True)
            return self._send(403, {"error": "Access denied."})
        except ProtectedNote as error:
            return self._send(403, {"error": str(error)})
        except WikiBusy:
            return self._send(503, {"error": "Wiki is refreshing; save will retry."})
        except (Conflict, ReviewConflict):
            print(json.dumps({"event": "editor_save", "outcome": "conflict"}), flush=True)
            return self._send(
                409,
                {
                    "error": "The note or generated version changed, or the Wiki is refreshing. Reload and try again."
                },
            )
        except (OSError, ValueError, TypeError, KeyError, Invalid, ReviewInvalid, sqlite3.Error):
            return self._send(400, {"error": "Unable to save this note."})

    def do_PUT(self):
        return self._send(405, {"error": "Not supported."})

    def do_DELETE(self):
        return self._send(405, {"error": "Not supported."})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=pathlib.Path, required=True)
    parser.add_argument("--owner-id", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.editor = Editor(args.root, args.owner_id)
    server.serve_forever()
