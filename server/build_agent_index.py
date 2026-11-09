#!/usr/bin/env python3
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from wiki_common import WikiNote, iter_vault_markdown, load_note

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
SITE_DATA_DIR = PROJECT_ROOT / "site-data"


def note_to_dict(note: WikiNote, backlinks: list[str]) -> dict:
    return {
        "id": note.id,
        "path": note.path,
        "title": note.title,
        "type": note.type,
        "tags": note.tags,
        "summary": note.summary,
        "key_facts": note.key_facts,
        "links": note.links,
        "backlinks": sorted(backlinks),
        "sources": note.sources,
        "source_profile": note.source_profile,
        "source_agent_role": note.source_agent_role,
        "confidence": note.confidence,
        "privacy": note.privacy,
        "updated": note.updated,
        "size_chars": note.size_chars,
        "content_hash": note.content_hash,
    }


def build_agent_index(vault_dir: Path = VAULT_DIR) -> dict:
    notes = []
    for path in iter_vault_markdown(vault_dir):
        note = load_note(path, vault_dir)
        if note.privacy == "raw-source":
            continue
        notes.append(note)
    known = {n.id for n in notes}
    backlinks: dict[str, set[str]] = {n.id: set() for n in notes}
    for note in notes:
        for link in note.links:
            if link in known:
                backlinks.setdefault(link, set()).add(note.id)
    sorted_notes = sorted(notes, key=lambda n: (n.type, n.title.lower()))
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "schema_version": 1,
        "root": str(vault_dir),
        "notes": [note_to_dict(n, list(backlinks.get(n.id, set()))) for n in sorted_notes],
    }


def write_agent_index(project_root: Path = PROJECT_ROOT) -> dict:
    data = build_agent_index(project_root / "vault")
    outputs = [
        project_root / "vault" / "_meta" / "agent-index.json",
        project_root / "site-data" / "agent-index.json",
    ]
    for output in outputs:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data


def main() -> None:
    data = write_agent_index()
    print(
        json.dumps(
            {
                "notes": len(data["notes"]),
                "sensitive_review": sum(
                    1 for n in data["notes"] if n["privacy"] == "sensitive-review"
                ),
                "output": "vault/_meta/agent-index.json",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
