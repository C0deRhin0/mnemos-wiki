import io
from pathlib import Path
import shutil
import subprocess
import sys
import sqlite3
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from owner_store import OwnerNotes, Conflict
from attachments import Attachments, save_stream, open_stream
from access import allow_mutation, AccessDenied
from wiki_code_format import format_code_references
from project_source import review_source, source_markdown
from settings import ORIGIN


def test_revision_history_and_conflict(tmp_path):
    store = OwnerNotes(tmp_path / "vault", tmp_path / "private")
    first = store.save(None, "# First draft")
    second = store.save(first["id"], "# New draft", first["revision"])
    with pytest.raises(Conflict):
        store.save(first["id"], "# Stale save", first["revision"])
    assert store.get(first["id"])["revision"] == second["revision"]
    assert "First draft" in str(store.revision(first["id"], first["revision"]))
    store.delete(first["id"], second["revision"])
    assert len(store.trash()) == 1


def test_mutation_guard_and_formatting():
    assert allow_mutation(ORIGIN, "application/json", "1")
    for args in [
        ("https://other.example", "application/json", "1"),
        (ORIGIN, "text/plain", "1"),
        (ORIGIN, "application/json", None),
    ]:
        with pytest.raises(AccessDenied):
            allow_mutation(*args)
    assert "`add_wiki_todo`" in format_code_references("Call add_wiki_todo here.")


def test_attachment(tmp_path):
    (tmp_path / "attachments").mkdir()
    store = Attachments(tmp_path)
    receipt = save_stream(store, "fixture.txt", io.BytesIO(b"example"), 7)
    meta, stream = open_stream(store, receipt["id"])
    with stream:
        assert stream.read() == b"example"
    assert meta["size"] == 7


def test_pinned_source():
    ref = {
        "kind": "repository",
        "url": "https://github.com/example/observatory",
        "commit": "a" * 40,
        "docs_path": "docs",
    }
    assert review_source(None, ref) == ref
    assert ref["commit"] in source_markdown(ref)
    with pytest.raises(ValueError):
        review_source(None, dict(ref, commit="main"))


def test_import_and_recovery(tmp_path):
    for name in ["server", "src", "examples", "ui"]:
        shutil.copytree(
            ROOT / name,
            tmp_path / name,
            ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
        )
    shutil.copy(ROOT / "requirements.txt", tmp_path)

    def run(*args):
        subprocess.run([sys.executable, *args], cwd=tmp_path, check=True)

    run("server/manage.py", "demo")
    source = tmp_path / "runtime/imports"
    logs = source / "cron/output"
    logs.mkdir(parents=True)
    shutil.copy(ROOT / "examples/services.yaml", source)
    (logs / "2025-05-10_08-00-00.md").write_text(
        "# Cron Job: Sky review\n\n## Response\n\nClear skies recorded."
    )
    with sqlite3.connect(source / "state.db") as db:
        db.executescript("""
          CREATE TABLE sessions(id,title,source,started_at,ended_at,message_count,tool_call_count);
          CREATE TABLE messages(session_id,active,role,content,timestamp);
          INSERT INTO sessions VALUES('sample','Observation','cli',1700000000,1700000010,2,0);
          INSERT INTO messages VALUES('sample',1,'user','Review the sky map for missing fields.',1700000000);
          INSERT INTO messages VALUES('sample',1,'assistant','Outcome: The station recorded cloud cover and exposure time.',1700000010);
        """)
    for kind in ("services", "cron", "sessions"):
        run("server/generate_vault.py", kind)
    assert list((tmp_path / "vault/sessions").glob("*.md"))
    assert len(list((tmp_path / "vault/cron-archives").rglob("*.md"))) >= 2
    run("server/manage.py", "build")
    run("server/audit_wiki.py", "--write-report")
    run("server/build_export.py", str(tmp_path / "site-data"), str(tmp_path / "export"))
    assert (tmp_path / "export/manifest.json").exists()
    backup = tmp_path.parent / "snapshot.tar.gz"
    restored = tmp_path.parent / "restored"
    run("server/backup.py", "snapshot", ".", backup)
    run("server/backup.py", "unpack", backup, restored)
    assert (restored / "dist/current").is_symlink()
    subprocess.run([sys.executable, "server/manage.py", "build"], cwd=restored, check=True)


def test_reference_matches_handlers():
    from reference import documents

    for name, text in documents():
        assert (ROOT / "docs" / name).read_text() == text
