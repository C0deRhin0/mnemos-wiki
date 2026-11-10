"""Single-owner launcher. Keep the private runtime beside this checkout."""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

from settings import ROOT, ORIGIN

os.umask(0o077)
RUNTIME = ROOT / "runtime"
VAULT = ROOT / "vault"
SERVER = ROOT / "server"


def initialize(demo=False):
    for name in (
        "runtime/editor-organization",
        "runtime/continuity-private",
        "vault/attachments",
        "vault/owner",
        "vault/standards",
        "site-data",
    ):
        (ROOT / name).mkdir(parents=True, exist_ok=True)
    state = RUNTIME / "editor-organization/spaces.json"
    if not state.exists():
        state.write_text('{"spaces": {}, "assignments": {}}')
    policy = RUNTIME / "grants.json"
    if not policy.exists():
        policy.write_text('{"clients": {}}')
    if demo:
        from owner_store import OwnerNotes
        from hashlib import sha256

        store = OwnerNotes(VAULT, RUNTIME / "owner-editor")
        for path in sorted((ROOT / "examples/notes").glob("*.md")):
            ident = sha256(("mnemos-example-" + path.stem).encode()).hexdigest()[:32]
            if not (VAULT / "owner" / (ident + ".md")).exists():
                store.save(None, path.read_text(), create_id=ident)


def build():
    from wiki_standards import STANDARDS, standard_note
    from build_graph import write_graph
    from build_agent_index import write_agent_index
    from build_search_index import rebuild
    from lint_wiki import lint, write_reports
    import build_wiki

    with (RUNTIME / "rebuild-on-change.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for key, spec in STANDARDS.items():
            path = VAULT / "standards" / (key + ".md")
            from datetime import date

            day = date.today().isoformat()
            text = (
                f"---\ntitle: {json.dumps(spec['title'])}\ncreated: {day}\nupdated: {day}\n"
                'type: note\ntags: ["standard"]\nsources: ["wiki_standards.py"]\nconfidence: high\n---\n\n'
                + standard_note(spec)
            )
            if not path.exists() or not path.read_text().endswith(
                "\n---\n\n" + standard_note(spec)
            ):
                path.write_text(text)
        write_graph()
        write_agent_index()
        if (
            rebuild(with_embeddings=os.getenv("MNEMOS_EMBEDDINGS") == "1", include_raw=False).get(
                "status"
            )
            == "skipped"
        ):
            raise RuntimeError("Index busy")
        report = lint()
        write_reports(report)
        if any(issue["severity"] == "critical" for issue in report["issues"]):
            raise RuntimeError("Review site-data/wiki-lint-report.json before publishing")
        build_wiki.main()


def changes():
    for directory, pattern in [
        (VAULT, "*.md"),
        (RUNTIME / "editor-overlays", "*.json"),
        (RUNTIME / "editor-organization", "spaces.json"),
        (VAULT / "attachments", "*.json"),
    ]:
        for path in directory.rglob(pattern):
            try:
                yield str(path), path.stat().st_mtime_ns
            except FileNotFoundError:
                continue


def serve():
    owner = int(os.environ.get("MNEMOS_OWNER_ID", "0"))
    if bool(owner) != ORIGIN.startswith("https://"):
        raise ValueError("Set both MNEMOS_OWNER_ID and HTTPS MNEMOS_ORIGIN for proxied access")
    instance = (RUNTIME / "instance.lock").open("a")
    fcntl.flock(instance, fcntl.LOCK_EX | fcntl.LOCK_NB)
    last = dict(changes())
    build()
    children = []

    def launch(script, *args):
        children.append(subprocess.Popen([sys.executable, SERVER / script, *args], cwd=ROOT))

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        launch("write_gateway.py", ROOT)
        model = RUNTIME / "models/bge-small-en-v1.5"
        launch(
            "live_reader.py",
            "--root",
            ROOT,
            "--socket",
            RUNTIME / "read.sock",
            "--policy",
            RUNTIME / "grants.json",
            *(["--model-dir", model] if os.getenv("MNEMOS_EMBEDDINGS") == "1" else []),
        )
        launch("editor_service.py", "--root", ROOT, "--owner-id", str(owner), "--port", "8765")
        print("Mnemos Wiki at", ORIGIN, flush=True)
        tick = 0
        while True:
            time.sleep(2)
            for child in children:
                if child.poll() is not None:
                    raise RuntimeError(f"{child.args[1]} exited")
            tick += 1
            if tick % 5 == 0:
                try:
                    subprocess.run([sys.executable, SERVER / "ingestion_retry.py"], timeout=60)
                except subprocess.TimeoutExpired:
                    print("Writer busy. Checking queued receipts next cycle.", file=sys.stderr)
            current = dict(changes())
            if current != last:
                if subprocess.run([sys.executable, __file__, "build"]).returncode == 0:
                    last = current
    finally:
        for child in children:
            child.terminate()
        for child in children:
            child.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["demo", "build", "serve"])
    args = parser.parse_args()
    if args.action == "demo" and (VAULT / "owner").exists() and any((VAULT / "owner").glob("*.md")):
        raise SystemExit(
            "Demo requires an empty owner collection. Use build or serve to preserve existing notes."
        )
    initialize(args.action == "demo")
    if args.action == "serve":
        serve()
    else:
        build()
