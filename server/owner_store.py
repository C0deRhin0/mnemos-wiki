"""Owner-note storage; no network server or production bindings."""

from __future__ import annotations
import datetime, fcntl, hashlib, json, os, re, secrets, stat
from pathlib import Path

ID = re.compile(r"[0-9a-f]{32}\Z")
MAX_BODY = 100000


class Conflict(Exception):
    pass


class Invalid(Exception):
    pass


class OwnerNotes:
    def __init__(self, vault: Path, state: Path):
        self.vault = Path(vault)
        self.state = Path(state)

    def _dir(self):
        p = self.vault / "owner"
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        if p.is_symlink() or not p.is_dir():
            raise Invalid("invalid note directory")
        return p

    def _read(self, p):
        try:
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise Invalid("not found")
                b = f.read(500001)
            if len(b) > 500000:
                raise Invalid("not found")
            return b
        except (OSError, UnicodeError):
            raise Invalid("not found") from None

    def _lock(self):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(
            self.state / "owner-editor.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def get(self, note_id):
        if not ID.fullmatch(note_id or ""):
            raise Invalid("not found")
        b = self._read(self._dir() / (note_id + ".md"))
        text = b.decode("utf-8")
        if not text.startswith("---\n") or "\n---\n\n" not in text:
            raise Invalid("invalid note")
        header = text.split("\n---\n\n", 1)[0]
        created = re.search(r"(?m)^created_at: ([0-9T:+.Z-]+)$", header) or re.search(
            r"(?m)^created: (\d{4}-\d{2}-\d{2})$", header
        )
        updated = re.search(r"(?m)^updated: (\d{4}-\d{2}-\d{2})$", header)
        return {
            "id": note_id,
            "updated": updated.group(1) if updated else None,
            "markdown": text.split("\n---\n\n", 1)[1],
            "revision": hashlib.sha256(b).hexdigest(),
            "created_at": created.group(1) if created else None,
        }

    def delete(self, note_id, expected_revision):
        if not ID.fullmatch(note_id or ""):
            raise Invalid("not found")
        lock = self._lock()
        try:
            source = self._dir() / (note_id + ".md")
            data = self._read(source)
            revision = hashlib.sha256(data).hexdigest()
            if not expected_revision or not secrets.compare_digest(expected_revision, revision):
                raise Conflict("note changed")
            trash = self.state / "deleted"
            trash.mkdir(mode=0o750, parents=True, exist_ok=True)
            if trash.is_symlink() or not trash.is_dir():
                raise Invalid("invalid recovery directory")
            # Generated owns the scheduled VPS backup and must be able to traverse recovery.
            os.chmod(trash, 0o750)
            target = trash / (note_id + "-" + revision + "-" + secrets.token_hex(8) + ".md")
            # ProtectSystem bind mounts can make an atomic rename across the two paths
            # fail with EXDEV. Persist and verify the recovery copy before unlinking.
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if hashlib.sha256(self._read(target)).hexdigest() != revision:
                raise Invalid("recovery verification failed")
            fd = os.open(trash, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
            source.unlink()
            fd = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
            return {"id": note_id}
        finally:
            os.close(lock)

    def save(self, note_id, content, expected_revision=None, *, create_id=None):
        if create_id is not None and (note_id is not None or not ID.fullmatch(create_id)):
            raise Invalid("invalid create ID")
        if note_id is not None and not ID.fullmatch(note_id):
            raise Invalid("invalid id")
        if (
            not isinstance(content, str)
            or not content.strip()
            or len(content) > MAX_BODY
            or "\x00" in content
        ):
            raise Invalid("invalid content")
        # Refuse metadata injection; the editor generates its own fixed frontmatter.
        if content.startswith("---\n"):
            raise Invalid("frontmatter is managed")
        title = next(
            (x[2:].strip() for x in content.splitlines() if x.startswith("# ") and x[2:].strip()),
            "Untitled",
        )
        if len(title) > 120 or "\n" in title:
            raise Invalid("invalid title")
        lock = self._lock()
        try:
            d = self._dir()
            new = note_id is None
            if new:
                note_id = create_id or secrets.token_hex(16)
            target = d / (note_id + ".md")
            if not new:
                previous = self._read(target)
                actual = hashlib.sha256(previous).hexdigest()
                if not expected_revision or not secrets.compare_digest(expected_revision, actual):
                    raise Conflict("note changed")
                previous_text = previous.decode("utf-8").split("\n---\n\n", 1)[0]
                match = re.search(r"(?m)^created: (\d{4}-\d{2}-\d{2})$", previous_text)
                if not match:
                    raise Invalid("invalid note")
                created = match.group(1)
                match_time = re.search(r"(?m)^created_at: ([0-9T:+.Z-]+)$", previous_text)
                created_at = match_time.group(1) if match_time else None
                history = self.state / "history" / note_id
                history.mkdir(mode=0o700, parents=True, exist_ok=True)
                if history.is_symlink():
                    raise Invalid("invalid history directory")
                history_path = history / (actual + ".md")
                try:
                    hfd = os.open(
                        history_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                    )
                    with os.fdopen(hfd, "wb") as f:
                        f.write(previous)
                        f.flush()
                        os.fsync(f.fileno())
                    hdir = os.open(history, os.O_RDONLY | os.O_DIRECTORY)
                    os.fsync(hdir)
                    os.close(hdir)
                except FileExistsError:
                    if self._read(history_path) != previous:
                        raise Invalid("revision history mismatch")
            elif target.exists():
                raise Conflict("collision")
            day = datetime.date.today().isoformat()
            if new:
                created = day
                created_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            meta = [
                "---",
                "title: " + json.dumps(title, ensure_ascii=False),
                "created: " + created,
                "updated: " + day,
                "type: note",
                "tags: []",
                "sources: []",
                "confidence: high",
                "source_profile: owner",
                "---",
                "",
            ]
            if created_at:
                meta.insert(-2, "created_at: " + created_at)
            data = ("\n".join(meta) + "\n" + content.rstrip() + "\n").encode("utf-8")
            # The directory's setgid group is the Wiki reader group; its build/index
            # processes must be able to read newly created owner notes.
            temp = d / (".tmp-" + secrets.token_hex(16))
            fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp, target)
                dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
                os.fsync(dfd)
                os.close(dfd)
            finally:
                if temp.exists():
                    temp.unlink()
            return {"id": note_id, "revision": hashlib.sha256(data).hexdigest()}
        finally:
            os.close(lock)

    def _archived(self, path, expected):
        raw = self._read(path)
        if not secrets.compare_digest(hashlib.sha256(raw).hexdigest(), expected):
            raise Invalid("Archived revision did not pass its integrity check.")
        text = raw.decode("utf-8")
        if not text.startswith("---\n") or "\n---\n\n" not in text:
            raise Invalid("Invalid archived note.")
        body = text.split("\n---\n\n", 1)[1]
        return raw, body

    def _history(self, note_id):
        if not isinstance(note_id, str) or not ID.fullmatch(note_id):
            raise Invalid("Unknown note.")
        base = self.state / "history"
        folder = base / note_id
        if base.is_symlink() or folder.is_symlink():
            raise Invalid("Invalid revision directory.")
        return folder

    def history(self, note_id):
        self.get(note_id)
        folder = self._history(note_id)
        versions = []
        for path in folder.glob("*.md"):
            if re.fullmatch(r"[0-9a-f]{64}", path.stem) and not path.is_symlink():
                stat_result = path.stat()
                versions.append(
                    {
                        "revision": path.stem,
                        "archived_at": datetime.datetime.fromtimestamp(
                            stat_result.st_mtime, datetime.timezone.utc
                        ).isoformat(),
                    }
                )
        return sorted(versions, key=lambda item: item["archived_at"], reverse=True)

    def revision(self, note_id, revision):
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise Invalid("Unknown revision.")
        self.get(note_id)
        return self._archived(self._history(note_id) / (revision + ".md"), revision)[1]

    def _trash_entry(self, key):
        if not isinstance(key, str):
            raise Invalid("Unknown trash entry.")
        match = re.fullmatch(r"([0-9a-f]{32})-([0-9a-f]{64})-[0-9a-f]{16}", key)
        if not match:
            raise Invalid("Unknown trash entry.")
        trash = self.state / "deleted"
        if trash.is_symlink():
            raise Invalid("Invalid recovery directory.")
        return trash / (key + ".md"), match.group(1), match.group(2)

    def trash(self):
        directory = self.state / "deleted"
        if directory.is_symlink():
            raise Invalid("Invalid recovery directory.")
        entries = []
        for candidate in directory.glob("*.md"):
            try:
                path, ident, revision = self._trash_entry(candidate.stem)
                if (self._dir() / (ident + ".md")).exists():
                    continue
                _, body = self._archived(path, revision)
                deleted = datetime.datetime.fromtimestamp(
                    path.stat().st_mtime, datetime.timezone.utc
                ).isoformat()
            except (Invalid, FileNotFoundError, UnicodeError):
                continue
            title = next(
                (
                    line[2:].strip()
                    for line in body.splitlines()
                    if line.startswith("# ") and line[2:].strip()
                ),
                "Untitled",
            )
            entries.append(
                {
                    "key": candidate.stem,
                    "id": "owner:" + ident,
                    "title": title,
                    "deleted_at": deleted,
                }
            )
        return sorted(entries, key=lambda item: item["deleted_at"], reverse=True)

    def purge_trash(self, keys):
        if not isinstance(keys, list) or not keys:
            raise Invalid("Select at least one deleted note.")
        entries = [self._trash_entry(key) for key in keys]
        lock = self._lock()
        try:
            for path, ident, revision in entries:
                if (self._dir() / (ident + ".md")).exists() or not path.is_file():
                    raise Invalid("Trash changed. Reopen Trash to review the current notes.")
                self._archived(path, revision)
            for path in dict.fromkeys(entry[0] for entry in entries):
                path.unlink()
            fd = os.open(entries[0][0].parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(lock)

    def restore(self, key, validate_attachments):
        archive, ident, revision = self._trash_entry(key)
        lock = self._lock()
        try:
            raw, body = self._archived(archive, revision)
            validate_attachments(body)
            folder = self._dir()
            target = folder / (ident + ".md")
            temporary = folder / (".tmp-" + secrets.token_hex(16))
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    raise Conflict("A note with this ID already exists.") from None
                dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            finally:
                temporary.unlink(missing_ok=True)
            archive.unlink()
            dfd = os.open(archive.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            return {"id": "owner:" + ident, "revision": revision}
        finally:
            os.close(lock)
