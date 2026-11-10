"""Isolated conflict/review model. No production vault writes or HTTP endpoint."""

from __future__ import annotations
import hashlib, json, os, re, secrets, fcntl
from pathlib import Path


class Conflict(Exception):
    pass


class Invalid(Exception):
    pass


def sha(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


class GeneratedReviews:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, doc_id):
        if not isinstance(doc_id, str) or not doc_id or len(doc_id) > 512 or "\x00" in doc_id:
            raise Invalid("invalid document")
        return self.root / (sha(doc_id) + ".json")

    def _lock(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def _record(self, p):
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(2_000_001)
        if len(raw) > 2_000_000:
            raise Invalid("invalid record")
        try:
            r = json.loads(raw)
        except (ValueError, UnicodeError):
            raise Invalid("invalid record") from None
        if (
            not isinstance(r, dict)
            or not isinstance(r.get("document_id"), str)
            or not isinstance(r.get("owner_text"), str)
            or not isinstance(r.get("base_text"), str)
        ):
            raise Invalid("invalid record")
        if self._path(r["document_id"]) != p or r.get("base_revision") != sha(r["base_text"]):
            raise Invalid("invalid record")
        return r

    def records(self):
        if not self.root.exists():
            return []
        return [
            self._record(p)
            for p in sorted(self.root.glob("*.json"))
            if re.fullmatch("[0-9a-f]{64}\\.json", p.name)
        ]

    def inspect(self, doc_id, current_generated):
        p = self._path(doc_id)
        try:
            r = self._record(p)
        except FileNotFoundError:
            return {"state": "unedited", "generated_revision": sha(current_generated)}
        if r["document_id"] != doc_id:
            raise Invalid("invalid record")
        return {
            "state": "review_needed" if r["base_revision"] != sha(current_generated) else "current",
            "owner_text": r["owner_text"],
            "owner_revision": sha(r["owner_text"]),
            "base_text": r["base_text"],
            "base_revision": r["base_revision"],
            "generated_text": current_generated,
            "generated_revision": sha(current_generated),
        }

    def save(
        self,
        doc_id,
        generated,
        owner_text,
        expected_owner_revision=None,
        reviewed_generated_revision=None,
        expected_generated_revision=None,
    ):
        if (
            not isinstance(generated, str)
            or not isinstance(owner_text, str)
            or len(owner_text) > 600_000
        ):
            raise Invalid("invalid content")
        lock = self._lock()
        try:
            prior = self.inspect(doc_id, generated)
            if expected_generated_revision is not None and not secrets.compare_digest(
                expected_generated_revision, sha(generated)
            ):
                raise Conflict("generated version changed")
            if prior["state"] != "unedited":
                if not expected_owner_revision or not secrets.compare_digest(
                    expected_owner_revision, prior["owner_revision"]
                ):
                    raise Conflict("owner version changed")
                p = self._path(doc_id)
                fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    previous = f.read()
                # History is outside the watched overlay directory; otherwise the Wiki
                # watcher can encounter private per-note directories it cannot traverse.
                history = self.root.parent / "editor-history" / sha(doc_id)
                history.mkdir(mode=0o700, parents=True, exist_ok=True)
                archive = history / (hashlib.sha256(previous).hexdigest() + ".json")
                try:
                    fd = os.open(
                        archive, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
                    )
                    with os.fdopen(fd, "wb") as f:
                        f.write(previous)
                        f.flush()
                        os.fsync(f.fileno())
                    fd = os.open(history, os.O_RDONLY | os.O_DIRECTORY)
                    os.fsync(fd)
                    os.close(fd)
                except FileExistsError:
                    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(fd, "rb") as f:
                        if f.read() != previous:
                            raise Invalid("history mismatch")
                # Saving edits must not silently acknowledge a newer generated version.
                if reviewed_generated_revision is not None:
                    if not secrets.compare_digest(reviewed_generated_revision, sha(generated)):
                        raise Conflict("generated version changed")
                    base_revision = sha(generated)
                    base_text = generated
                else:
                    base_revision = prior["base_revision"]
                    base_text = prior["base_text"]
            else:
                base_revision = sha(generated)
                base_text = generated
            record = {
                "document_id": doc_id,
                "base_revision": base_revision,
                "base_text": base_text,
                "owner_text": owner_text,
            }
            p = self._path(doc_id)
            tmp = self.root / (".tmp-" + secrets.token_hex(16))
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(record, f, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, p)
                fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                os.fsync(fd)
                os.close(fd)
            finally:
                if tmp.exists():
                    tmp.unlink()
            return self.inspect(doc_id, generated)
        finally:
            os.close(lock)
