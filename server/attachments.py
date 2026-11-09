"""Owner-managed attachment storage; files are immutable and addressed by random IDs."""

import base64, binascii, json, os, re, secrets, stat, sqlite3, datetime, hashlib
from pathlib import Path
from owner_store import Invalid

MAX_FILE = 32 * 1024 * 1024
ID = re.compile(r"[a-f0-9]{32}\Z")


class Attachments:
    def __init__(self, vault):
        self.root = Path(vault) / "attachments"

    def _directory(self):
        if self.root.is_symlink() or not self.root.is_dir():
            raise Invalid("attachment storage unavailable")
        return self.root

    def save(self, name, encoded):
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 200
            or any(ord(c) < 32 for c in name)
        ):
            raise Invalid("invalid filename")
        name = name.replace("\\", "/").split("/")[-1]
        if (
            not name
            or name in (".", "..")
            or not isinstance(encoded, str)
            or len(encoded) > ((MAX_FILE + 2) // 3) * 4
        ):
            raise Invalid("invalid attachment")
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise Invalid("invalid attachment") from None
        if not data or len(data) > MAX_FILE:
            raise Invalid("invalid attachment size")
        mime = "application/octet-stream"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif data.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif data.startswith((b"GIF87a", b"GIF89a")):
            mime = "image/gif"
        elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
            mime = "image/webp"
        root = self._directory()
        ident = secrets.token_hex(16)
        content = root / (ident + ".blob")
        meta = root / (ident + ".json")
        meta_temp = root / (".tmp-" + ident)
        created_blob = False
        created_meta = False
        try:
            fd = os.open(content, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
            created_blob = True
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            fd = os.open(meta_temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
            with os.fdopen(fd, "w") as f:
                json.dump(
                    {
                        "name": name,
                        "mime": mime,
                        "size": len(data),
                        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    },
                    f,
                )
                f.flush()
                os.fsync(f.fileno())
            os.replace(meta_temp, meta)
            created_meta = True
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
        except OSError:
            meta_temp.unlink(missing_ok=True)
            if created_blob:
                content.unlink(missing_ok=True)
            if created_meta:
                meta.unlink(missing_ok=True)
            raise
        return {
            "id": ident,
            "name": name,
            "mime": mime,
            "size": len(data),
            "url": "/wiki-editor/api/files/" + ident,
        }

    def read(self, ident):
        if not ID.fullmatch(ident or ""):
            raise Invalid("unavailable")
        root = self._directory()

        def read_limited(path, limit):
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                b = f.read(limit + 1)
            if len(b) > limit:
                raise Invalid("unavailable")
            return b

        meta = json.loads(read_limited(root / (ident + ".json"), 4096))
        data = read_limited(root / (ident + ".blob"), MAX_FILE)
        if (
            not isinstance(meta, dict)
            or meta.get("size") != len(data)
            or meta.get("mime")
            not in (
                "application/octet-stream",
                "image/png",
                "image/jpeg",
                "image/gif",
                "image/webp",
            )
            or not isinstance(meta.get("name"), str)
        ):
            raise Invalid("unavailable")
        return meta, data


# Streaming transport avoids loading large photos or videos into server memory.
MAX_STREAM_FILE = 1024 * 1024 * 1024
MIN_FREE_AFTER_UPLOAD = 5 * 1024 * 1024 * 1024


def _mime(prefix):
    if prefix.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if prefix.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if prefix.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def save_stream(store, name, stream, length, *, ident=None):
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 200
        or any(ord(c) < 32 for c in name)
    ):
        raise Invalid("invalid filename")
    name = name.replace("\\", "/").split("/")[-1]
    if (
        not name
        or name in (".", "..")
        or not isinstance(length, int)
        or not 0 < length <= MAX_STREAM_FILE
    ):
        raise Invalid("invalid attachment size")
    root = store._directory()
    space = os.statvfs(root)
    if space.f_bavail * space.f_frsize - length < MIN_FREE_AFTER_UPLOAD:
        raise Invalid("Insufficient free space for this upload.")
    ident = ident or secrets.token_hex(16)
    if not ID.fullmatch(ident):
        raise Invalid("invalid attachment id")
    content = root / (ident + ".blob")
    meta = root / (ident + ".json")
    meta_temp = root / (".tmp-" + ident)
    remaining = length
    prefix = b""
    created_blob = False
    created_meta = False
    try:
        fd = os.open(content, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
        created_blob = True
        with os.fdopen(fd, "wb") as f:
            while remaining:
                chunk = stream.read(min(1024 * 1024, remaining))
                if not chunk:
                    raise Invalid("incomplete upload")
                if not prefix:
                    prefix = chunk[:16]
                f.write(chunk)
                remaining -= len(chunk)
            f.flush()
            os.fsync(f.fileno())
        mime = _mime(prefix)
        fd = os.open(meta_temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
        with os.fdopen(fd, "w") as f:
            json.dump(
                {
                    "name": name,
                    "mime": mime,
                    "size": length,
                    "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                },
                f,
            )
            f.flush()
            os.fsync(f.fileno())
        os.replace(meta_temp, meta)
        created_meta = True
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        os.fsync(fd)
        os.close(fd)
    except BaseException:
        meta_temp.unlink(missing_ok=True)
        if created_blob:
            content.unlink(missing_ok=True)
        if created_meta:
            meta.unlink(missing_ok=True)
        raise
    return {
        "id": ident,
        "name": name,
        "mime": mime,
        "size": length,
        "url": "/wiki-editor/api/files/" + ident,
    }


def open_stream(store, ident):
    if not ID.fullmatch(ident or ""):
        raise Invalid("unavailable")
    root = store._directory()
    fd = os.open(root / (ident + ".json"), os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        raw = f.read(4097)
    if len(raw) > 4096:
        raise Invalid("unavailable")
    meta = json.loads(raw)
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("name"), str)
        or meta.get("mime")
        not in ("application/octet-stream", "image/png", "image/jpeg", "image/gif", "image/webp")
        or not isinstance(meta.get("size"), int)
        or not 0 < meta["size"] <= MAX_STREAM_FILE
    ):
        raise Invalid("unavailable")
    fd = os.open(root / (ident + ".blob"), os.O_RDONLY | os.O_NOFOLLOW)
    if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_size != meta["size"]:
        os.close(fd)
        raise Invalid("unavailable")
    return meta, os.fdopen(fd, "rb")


def reference_map(root):
    """Conservatively protect links from live notes, overlays, and revision history."""
    root = Path(root)
    found = {}
    needle = re.compile(rb"/wiki-editor/api/files/([a-f0-9]{32})(?![a-f0-9])")
    paths = [
        (root / "vault", "*.md"),
        (root / "runtime/editor-overlays", "*.json"),
        (root / "runtime/editor-history", "*.json"),
        (root / "runtime/owner-editor/history", "*.md"),
        (root / "runtime/owner-editor/deleted", "*.md"),
    ]
    for base, pattern in paths:
        if not base.exists():
            continue
        if base.is_symlink():
            raise Invalid("reference scan unavailable")
        for path in base.rglob(pattern):
            note = None
            if base == root / "vault":
                relative = path.relative_to(base).as_posix().removesuffix(".md")
                if relative.startswith("owner/") and ID.fullmatch(relative[6:]):
                    note = "owner:" + relative[6:]
                elif not relative.startswith("_meta/"):
                    note = "generated:" + relative

            def record(matches):
                for match in matches:
                    uses = found.setdefault(match.decode("ascii"), set())
                    uses.add(note)

            if path.is_symlink():
                raise Invalid("reference scan unavailable")
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    tail = b""
                    while chunk := f.read(65536):
                        data = tail + chunk
                        record(needle.findall(data))
                        tail = data[-128:]
            except PermissionError:
                # Some published research sources are intentionally owner-only on disk.
                # Use their already-published indexed body only when it is demonstrably
                # newer than the source and no overlay can hide its original references.
                try:
                    rel = path.relative_to(root / "vault").as_posix()
                    ident = rel.removesuffix(".md")
                    overlay = (
                        root
                        / "runtime/editor-overlays"
                        / (hashlib.sha256(("generated:" + ident).encode()).hexdigest() + ".json")
                    )
                    if overlay.exists():
                        raise Invalid("reference scan unavailable")
                    db = root / "site-data/wiki-search.sqlite"
                    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as c:
                        row = c.execute(
                            "SELECT body,indexed_at FROM notes WHERE path=?", (rel,)
                        ).fetchone()
                    if (
                        not row
                        or path.stat().st_mtime
                        > datetime.datetime.fromisoformat(row[1]).timestamp()
                    ):
                        raise Invalid("reference scan unavailable")
                    record(needle.findall(row[0].encode()))
                except (OSError, ValueError, sqlite3.Error, TypeError):
                    raise Invalid("reference scan unavailable") from None
            except OSError:
                raise Invalid("reference scan unavailable") from None
    return found


def referenced_ids(root):
    return set(reference_map(root))


def inventory(store, root):
    refs = reference_map(root)
    try:
        with (Path(root) / "dist/current/assets/graph.json").open(encoding="utf-8") as handle:
            graph = json.load(handle)
        published = {
            node["id"][11:]
            for node in graph.get("nodes", [])
            if node.get("type") == "attachment" and node["id"].startswith("attachment/")
        }
    except (OSError, ValueError):
        published = None
    items = []
    for path in sorted(store._directory().glob("*.json")):
        if not ID.fullmatch(path.stem):
            continue
        meta, handle = open_stream(store, path.stem)
        handle.close()
        uses = refs.get(path.stem, set())
        items.append(
            {
                "id": path.stem,
                "name": meta["name"],
                "size": meta["size"],
                "mime": meta["mime"],
                "referenced": bool(uses),
                "notes": sorted(key for key in uses if key),
                "retained": None in uses,
                "published": None if published is None else path.stem in published,
            }
        )
    return items


def delete_unreferenced(store, root, ident):
    if not ID.fullmatch(ident or ""):
        raise Invalid("unavailable")
    if ident in referenced_ids(root):
        raise Invalid("File is referenced by a note or its history.")
    meta, f = open_stream(store, ident)
    f.close()
    d = store._directory()
    (d / (ident + ".blob")).unlink()
    (d / (ident + ".json")).unlink()
    fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    os.fsync(fd)
    os.close(fd)


def recent_files(store, limit=10):
    items = []
    for p in store._directory().glob("*.json"):
        if not ID.fullmatch(p.stem):
            continue
        try:
            meta, f = open_stream(store, p.stem)
            f.close()
            created = (
                meta.get("created_at")
                or datetime.datetime.fromtimestamp(
                    (store.root / (p.stem + ".blob")).stat().st_mtime, datetime.timezone.utc
                ).isoformat()
            )
            datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
            items.append(
                {
                    "id": p.stem,
                    "name": meta["name"],
                    "created_at": created,
                    "url": "/wiki-editor/api/files/" + p.stem,
                    "kind": "file",
                }
            )
        except (OSError, ValueError, TypeError, Invalid):
            continue
    return sorted(items, key=lambda x: x["created_at"], reverse=True)[:limit]
