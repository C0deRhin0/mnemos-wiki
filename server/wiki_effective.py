"""Read the effective owner-approved content of a generated Mnemos Wiki page.

The generated file remains unchanged. Overlay records live outside the vault;
corrupt records fail closed rather than silently falling back to another version.
"""

from __future__ import annotations
import hashlib, json, os, stat
from pathlib import Path

MAX_RECORD = 2_000_000


def read_effective_markdown(path: Path, vault: Path) -> str:
    path = Path(path)
    vault = Path(vault)
    relative = path.relative_to(vault)
    if not relative.parts or any(x in (".", "..") for x in relative.parts) or path.suffix != ".md":
        raise ValueError("invalid wiki path")
    if path.is_symlink() or any(
        vault.joinpath(*relative.parts[:i]).is_symlink() for i in range(1, len(relative.parts))
    ):
        raise ValueError("wiki symlink denied")
    if relative.parts[0] == "owner":
        return path.read_text(encoding="utf-8", errors="strict")
    doc_id = "generated:" + relative.as_posix().removesuffix(".md")
    key = hashlib.sha256(doc_id.encode()).hexdigest()
    record = vault.parent / "runtime" / "editor-overlays" / (key + ".json")
    try:
        fd = os.open(record, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return path.read_text(encoding="utf-8", errors="strict")
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("invalid overlay")
            raw = f.read(MAX_RECORD + 1)
        if len(raw) > MAX_RECORD:
            raise ValueError("invalid overlay")
        data = json.loads(raw)
        if (
            data.get("document_id") != doc_id
            or not isinstance(data.get("owner_text"), str)
            or not isinstance(data.get("base_text"), str)
        ):
            raise ValueError("invalid overlay")
        if hashlib.sha256(data["base_text"].encode()).hexdigest() != data.get("base_revision"):
            raise ValueError("invalid overlay base")
        return data["owner_text"]
    except (OSError, UnicodeError, ValueError, TypeError):
        raise ValueError("invalid overlay") from None
