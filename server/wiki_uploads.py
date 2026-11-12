"""Short-lived upload tickets for the owner-authorized Wiki Files endpoint."""

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import tempfile
import time
import zipfile
from contextlib import contextmanager

from attachments import ID, MAX_FILE, open_stream, save_stream
from owner_store import Invalid

TICKET_LIFETIME = 600
SHA256 = re.compile(r"[a-f0-9]{64}\Z")


@contextmanager
def uploads(editor):
    with sqlite3.connect(
        editor.runtime / "continuity-private" / "wiki-file-tickets.sqlite", timeout=5
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS uploads (
          id TEXT PRIMARY KEY, token_hash TEXT NOT NULL, name TEXT NOT NULL,
          size INTEGER NOT NULL, sha256 TEXT NOT NULL, expires INTEGER NOT NULL,
          receipt TEXT)""")
        yield db


def public_status(row):
    if row["receipt"]:
        return {"state": "uploaded", **json.loads(row["receipt"])}
    return {
        "state": "ready" if row["expires"] > time.time() else "expired",
        "upload_id": row["id"],
        "expires_at": row["expires"],
    }


def prepare_upload(editor, name, size, sha256):
    if (
        not isinstance(name, str)
        or not re.fullmatch(r"[^/\\\x00-\x1f\x7f]{1,180}\.zip", name, re.I)
        or not name.strip()
        or name.strip() != name
    ):
        raise ValueError("Supply the ZIP filename without directories.")
    if type(size) is not int or not 0 < size <= MAX_FILE:
        raise ValueError("A project archive must be between 1 byte and 32 MiB.")
    if not isinstance(sha256, str) or not SHA256.fullmatch(sha256):
        raise ValueError("Supply the lowercase SHA-256 of the final ZIP.")
    ident = secrets.token_hex(16)
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + TICKET_LIFETIME
    with uploads(editor) as db:
        # Completed tickets remain available for receipt lookup.
        db.execute(
            "DELETE FROM uploads WHERE expires<? AND receipt IS NULL",
            (expires - 2 * TICKET_LIFETIME,),
        )
        db.execute(
            "INSERT INTO uploads VALUES (?,?,?,?,?,?,NULL)",
            (ident, hashlib.sha256(token.encode()).hexdigest(), name, size, sha256, expires),
        )
    return {
        "state": "ready",
        "upload_id": ident,
        "upload_token": token,
        "expires_at": expires,
        "size": size,
        "sha256": sha256,
        "method": "PUT",
    }


def upload_status(editor, upload_id):
    if not isinstance(upload_id, str) or not ID.fullmatch(upload_id):
        raise ValueError("Supply a Wiki upload ID.")
    with uploads(editor) as db:
        row = db.execute("SELECT * FROM uploads WHERE id=?", (upload_id,)).fetchone()
    if not row:
        raise ValueError("Upload ticket unavailable. Prepare a new Wiki Files upload.")
    return public_status(row)


def send(conn, body):
    conn.sendall(json.dumps(body).encode() + b"\n")


def receive_upload(editor, conn, stream, args):
    ident, token, length = (args.get(k) for k in ("upload_id", "token", "size"))
    if (
        not isinstance(ident, str)
        or not ID.fullmatch(ident)
        or not isinstance(token, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token)
    ):
        return send(
            conn, {"state": "error", "status": 403, "error": "Invalid Wiki upload authorization."}
        )
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    with uploads(editor) as db:
        row = db.execute("SELECT * FROM uploads WHERE id=?", (ident,)).fetchone()
    if not row or not hmac.compare_digest(token_hash, row["token_hash"]):
        return send(
            conn, {"state": "error", "status": 403, "error": "Invalid Wiki upload authorization."}
        )
    if row["expires"] <= time.time():
        return send(
            conn,
            {"state": "error", "status": 410, "error": "Upload ticket expired. Prepare a new one."},
        )
    if type(length) is not int or length != row["size"]:
        return send(
            conn,
            {
                "state": "error",
                "status": 400,
                "error": "Content-Length must match the prepared ZIP size.",
            },
        )
    if row["receipt"]:
        return send(conn, public_status(row))
    # Do not keep the owner-mutation lock while waiting on a network sender.
    send(conn, {"state": "ready"})
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as spool:
        remaining = length
        while remaining:
            chunk = stream.read(min(1024 * 1024, remaining))
            if not chunk:
                return send(
                    conn,
                    {
                        "state": "error",
                        "status": 400,
                        "error": "ZIP upload ended early. Retry the same ticket.",
                    },
                )
            spool.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
        if digest.hexdigest() != row["sha256"]:
            return send(
                conn,
                {
                    "state": "error",
                    "status": 422,
                    "error": "ZIP SHA-256 did not match. Send the exact prepared file.",
                },
            )
        if not zipfile.is_zipfile(spool):
            return send(
                conn,
                {
                    "state": "error",
                    "status": 422,
                    "error": "The prepared bytes are not a ZIP archive.",
                },
            )
        spool.seek(0)
        with editor.owner_mutation_lock():
            root = editor.attachments._directory()
            # A previous process may have committed the file before it could
            # record the receipt. Use the ticket ID to recover that same file.
            if (root / (ident + ".json")).exists():
                meta, stored = open_stream(editor.attachments, ident)
                with stored:
                    stored_hash = hashlib.file_digest(stored, "sha256").hexdigest()
                if meta["name"] != row["name"] or stored_hash != row["sha256"]:
                    raise Invalid("An existing attachment conflicts with this ticket.")
                receipt = {"id": ident, **meta, "url": "/wiki-editor/api/files/" + ident}
            else:
                (root / (ident + ".blob")).unlink(missing_ok=True)
                receipt = save_stream(editor.attachments, row["name"], spool, length, ident=ident)
            receipt.update(upload_id=ident, file_id=ident, sha256=row["sha256"])
            with uploads(editor) as db:
                db.execute("UPDATE uploads SET receipt=? WHERE id=?", (json.dumps(receipt), ident))
    send(conn, {"state": "uploaded", **receipt})
