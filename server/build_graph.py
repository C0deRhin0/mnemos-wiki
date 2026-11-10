#!/usr/bin/env python3
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from wiki_common import iter_vault_markdown, load_note

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
DIST_DIR = PROJECT_ROOT / "dist"
ASSETS_DIR = DIST_DIR / "assets"
GRAPH_VAULT = VAULT_DIR / "_meta" / "graph.json"
GRAPH_DIST = ASSETS_DIR / "graph.json"


def _resolve_link(raw: str, known_nodes: set[str], stem_lookup: dict[str, str]) -> str | None:
    target = raw.strip().split("#", 1)[0].removesuffix(".md")
    if target in known_nodes:
        return target
    return stem_lookup.get(Path(target).stem)


def build_graph() -> dict:
    notes = [load_note(path, VAULT_DIR) for path in iter_vault_markdown(VAULT_DIR)]
    nodes = {
        note.id: {
            "id": note.id,
            "label": note.title,
            "type": note.type,
            "path": note.path,
            "url": "vault/" + note.path.replace(".md", ".html"),
            "summary": note.summary,
            "tags": note.tags,
        }
        for note in notes
    }
    from workspaces import Workspaces
    from space_tree import catalog, catalog_document, legacy_guide_section, location, graph_spaces

    state = Workspaces(VAULT_DIR.parent / "runtime").read()
    organization = catalog(
        state, ((note.id, note.title, note.body) for note in notes if catalog_document(note.id))
    )
    redirects = dict(state.get("legacy_note_redirects", {}))
    if redirects:
        redirects = {
            key: ("index" if target == "documents/project-portfolio" else target)
            for key, target in redirects.items()
        }
        redirects.update(
            {
                "projects/idea-inbox/index": "index",
                "projects/blueprints/index": "index",
                "documents/project-portfolio": "index",
            }
        )
    spaces = organization["names"]
    for note in notes:
        nodes[note.id]["workspace"] = location(note.id, organization)
    known_nodes = set(nodes)
    stem_lookup = {Path(note.id).stem: note.id for note in notes}
    links: list[dict] = []
    broken: list[str] = []
    for note in notes:
        for raw in note.links:
            alias_key = raw.strip().split("#", 1)[0].removesuffix(".md")
            target_id = _resolve_link(redirects.get(alias_key, raw), known_nodes, stem_lookup)
            if target_id is None:
                broken.append(f"{note.id} -> {raw}")
                continue
            if target_id == note.id or target_id not in known_nodes:
                continue
            links.append({"source": note.id, "target": target_id, "kind": "wikilink"})

    # Include only attachments actually linked from a note. Metadata is stored
    # separately from generated notes, so regeneration never deletes uploads.
    attachment_pattern = re.compile(r"/wiki-editor/api/files/([a-f0-9]{32})(?![a-f0-9])")
    attachment_ids = set()
    for note in notes:
        for ident in set(attachment_pattern.findall(note.body)):
            meta_path = VAULT_DIR / "attachments" / (ident + ".json")
            blob_path = VAULT_DIR / "attachments" / (ident + ".blob")
            if meta_path.is_symlink() or blob_path.is_symlink() or not blob_path.is_file():
                continue
            try:
                if meta_path.stat().st_size > 4096:
                    continue
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                name = meta["name"]
                if not isinstance(name, str) or not name or len(name) > 200:
                    continue
            except (OSError, ValueError, KeyError, TypeError):
                continue
            node_id = "attachment/" + ident
            nodes[node_id] = {
                "id": node_id,
                "label": name,
                "type": "attachment",
                "path": "Attachment",
                "url": "/wiki-editor/api/files/" + ident,
                "summary": "File attached to a Wiki note.",
                "tags": [],
                "workspace": nodes[note.id]["workspace"],
            }
            attachment_ids.add(node_id)
            links.append({"source": note.id, "target": node_id, "kind": "attachment"})

    for ident in tuple(nodes):
        if legacy_guide_section(ident):
            del nodes[ident]
    links = [edge for edge in links if edge["source"] in nodes and edge["target"] in nodes]
    graph_spaces(nodes, links, organization)

    seen = set()
    deduped = []
    for link in links:
        key = (link["source"], link["target"], link["kind"])
        if key not in seen:
            seen.add(key)
            deduped.append(link)

    return {
        "generated_at": datetime.now().isoformat(),
        "nodes": list(nodes.values()),
        "links": deduped,
        "stats": {
            "notes": len(notes),
            "attachments": len(attachment_ids),
            "spaces": len(spaces),
            "links": len(deduped),
        },
        "broken_links": broken,
    }


def write_graph() -> dict:
    data = build_graph()
    GRAPH_VAULT.parent.mkdir(parents=True, exist_ok=True)
    GRAPH_VAULT.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    GRAPH_DIST.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return data


if __name__ == "__main__":
    data = write_graph()
    print(
        json.dumps(
            {
                "notes": data["stats"]["notes"],
                "links": data["stats"]["links"],
                "broken": len(data["broken_links"]),
            },
            indent=2,
        )
    )
