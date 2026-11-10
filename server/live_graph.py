"""Overlay owner notes and organization on the latest built graph for prompt UI updates."""

import json, re, pathlib
from space_tree import location, graph_spaces, note_in_trash, note_icon, note_lock
from attachments import open_stream
from note_identity import category_for, verified_sources, current_checkpoint
from owner_store import Invalid


def build_live_graph(editor):
    root = editor.root
    path = root / "dist/current/assets/graph.json"
    path = path if path.is_file() else root / "dist/assets/graph.json"
    graph = json.loads(path.read_text(encoding="utf-8"))
    organization = editor.workspaces.catalog()
    nodes = {
        n["id"]: dict(n)
        for n in graph.get("nodes", [])
        if n.get("type") not in ("space", "attachment")
        and not n.get("id", "").startswith("owner/")
        and not note_in_trash(n["id"], organization)
    }
    links = [
        dict(l)
        for l in graph.get("links", [])
        if l.get("kind") not in ("space", "attachment")
        and l.get("source") in nodes
        and l.get("target") in nodes
    ]
    for ident, node in nodes.items():
        node["workspace"] = location(ident, organization)
    directory = editor.vault / "owner"
    owner_bodies = {}
    if directory.is_dir() and not directory.is_symlink():
        for p in directory.glob("*.md"):
            if not re.fullmatch("[0-9a-f]{32}", p.stem) or note_in_trash(
                "owner/" + p.stem, organization
            ):
                continue
            record = editor.notes.get(p.stem)
            body = record["markdown"]
            ident = "owner/" + p.stem
            title = next(
                (
                    line[2:].strip()
                    for line in body.splitlines()
                    if line.startswith("# ") and line[2:].strip()
                ),
                "Untitled",
            )
            space = location(ident, organization)
            nodes[ident] = {
                "id": ident,
                "label": title,
                "type": "note",
                "path": ident + ".md",
                "url": "/wiki-editor/?id=owner%3A" + p.stem,
                "summary": body[:280],
                "tags": [],
                "workspace": space,
            }
            owner_bodies[ident] = body
    checkpoints = {}
    citations = {}
    for ident, node in nodes.items():
        body = owner_bodies.get(ident, "")
        node["icon"] = note_icon(ident, organization)
        node["lock"] = note_lock(ident, organization)
        node["category"] = category_for(ident, body, organization)
        if ident in owner_bodies:
            refs = verified_sources(editor.runtime, ident, body)
            citations[ident] = refs
            snapshot = current_checkpoint(editor.runtime, ident, body, refs)
            if snapshot:
                checkpoints[snapshot["conversation_id"]] = ident
                node["session_status"] = snapshot["status"]
                node["topic"] = snapshot["topic"]
    for overlay in editor.reviews.records():
        ident = overlay["document_id"].removeprefix("generated:")
        if ident in nodes:
            citations[ident] = verified_sources(
                editor.runtime, ident, overlay.get("owner_text", "")
            )
    for ident, refs in citations.items():
        for key in {ref["conversation_id"] for ref in refs}:
            target = checkpoints.get(key)
            if target and target != ident:
                links.append({"source": ident, "target": target, "kind": "conversation-source"})
    graph_spaces(nodes, links, organization)
    known = set(nodes)
    stems = {pathlib.PurePosixPath(k).name: k for k in known}
    for ident, body in owner_bodies.items():
        for raw in re.findall(r"\[\[([^\]\|]+)(?:\|[^\]]+)?\]\]", body):
            key = raw.strip().split("#", 1)[0].removesuffix(".md")
            target = key if key in known else stems.get(pathlib.PurePosixPath(key).name)
            if target and target != ident:
                links.append({"source": ident, "target": target, "kind": "wikilink"})
        for fid in set(re.findall(r"/wiki-editor/api/files/([a-f0-9]{32})(?![a-f0-9])", body)):
            try:
                meta, stream = open_stream(editor.attachments, fid)
                stream.close()
            except (OSError, ValueError, Invalid):
                continue
            target = "attachment/" + fid
            nodes[target] = {
                "id": target,
                "label": meta["name"],
                "type": "attachment",
                "path": "Attachment",
                "url": "/wiki-editor/api/files/" + fid,
                "summary": "File attached to a Wiki note.",
                "tags": [],
                "workspace": nodes[ident]["workspace"],
            }
            links.append({"source": ident, "target": target, "kind": "attachment"})
    # Preserve published attachment nodes connected to backend-managed notes.
    prior = {n["id"]: n for n in graph.get("nodes", []) if n.get("type") == "attachment"}
    for link in graph.get("links", []):
        if (
            link.get("kind") == "attachment"
            and link.get("source") in nodes
            and link.get("target") in prior
        ):
            node = dict(prior[link["target"]])
            node["workspace"] = nodes[link["source"]].get("workspace", "generated")
            nodes[node["id"]] = node
            links.append(link)
    graph["nodes"] = list(nodes.values())
    graph["links"] = links
    graph["stats"] = {
        "notes": sum(
            n.get("type") not in ("space", "attachment") and not n.get("synthetic")
            for n in nodes.values()
        ),
        "spaces": sum(n.get("type") == "space" for n in nodes.values()),
        "attachments": sum(n.get("type") == "attachment" for n in nodes.values()),
        "links": len(links),
    }
    return graph
