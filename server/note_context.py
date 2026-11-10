"""Build an owner-only note context from the same graph as the browser."""

from collections import defaultdict
import json
from urllib.parse import quote, urlsplit, urlunsplit

from live_graph import build_live_graph


def reader_id(graph_id):
    return "owner:" + graph_id[6:] if graph_id.startswith("owner/") else "generated:" + graph_id


def get_context(editor, note_id):
    editor.get(note_id)
    graph_id = "owner/" + note_id[6:] if note_id.startswith("owner:") else note_id[10:]
    graph = build_live_graph(editor)
    nodes = {
        node["id"]: node
        for node in graph["nodes"]
        if node.get("type") not in ("space", "attachment")
    }
    neighbours = defaultdict(set)
    inbound, outbound, edges = set(), set(), set()
    for link in graph["links"]:
        source, target = link["source"], link["target"]
        if (
            link.get("kind") == "space"
            or source not in nodes
            or target not in nodes
            or source == target
        ):
            continue
        neighbours[source].add(target)
        neighbours[target].add(source)
        edges.add((source, target))
        if source == graph_id:
            outbound.add(target)
        if target == graph_id:
            inbound.add(source)

    def item(key):
        node = nodes[key]
        return {
            "id": reader_id(key),
            "title": node.get("label") or key,
            "type": node.get("type"),
            "space": node.get("workspace"),
        }

    def ordered(keys):
        return sorted(keys, key=lambda key: ((nodes[key].get("label") or key).casefold(), key))

    first = ordered(neighbours[graph_id])
    # Bound layout cost while keeping complete relationship lists available.
    levels = {graph_id: 0} if graph_id in nodes else {}
    levels.update({key: 1 for key in first[:24]})
    second = set().union(*(neighbours[key] for key in first[:24])) - set(levels)
    levels.update({key: 2 for key in ordered(second)[:24]})
    sources = []
    if graph_id in nodes:
        node_path = nodes[graph_id].get("path", "")
        if (
            node_path.endswith(".md")
            and not node_path.startswith("/")
            and ".." not in node_path.split("/")
        ):
            published = editor.root / "dist/current/vault" / (node_path[:-3] + ".html")
            if published.is_file():
                sources.append(
                    {
                        "label": "Published Wiki note",
                        "url": "/vault/" + quote(node_path[:-3] + ".html"),
                    }
                )
    metadata = {}
    if note_id.startswith("generated:"):
        try:
            index = json.loads(
                (editor.root / "site-data/agent-index.json").read_text(encoding="utf-8")
            )
            metadata = next(
                (note for note in index.get("notes", []) if note.get("id") == graph_id), {}
            )
        except (OSError, ValueError):
            pass
        seen = {item["url"] for item in sources}
        for value in metadata.get("sources", []):
            if not isinstance(value, str):
                continue
            try:
                parsed = urlsplit(value)
                if (
                    parsed.scheme not in ("https", "http")
                    or not parsed.hostname
                    or parsed.username
                    or parsed.password
                ):
                    continue
                # Citations can carry private query parameters. Show only the canonical path.
                canonical = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            except ValueError:
                continue
            if canonical not in seen:
                sources.append({"label": parsed.hostname, "url": canonical})
                seen.add(canonical)
    try:
        publication = json.loads(
            (editor.root / "dist/current/publication.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        publication = {}
    workspace = nodes.get(graph_id, {}).get("workspace")
    nearby = (
        key
        for key, node in nodes.items()
        if workspace
        and node.get("workspace") == workspace
        and key != graph_id
        and key not in neighbours[graph_id]
        and not key.startswith("_sections/")
    )
    return {
        "same_space": [item(key) for key in ordered(nearby)[:8]],
        "backlinks": [item(key) for key in ordered(inbound)],
        "outgoing": [item(key) for key in ordered(outbound)],
        "sources": sources,
        "source_date": metadata.get("updated"),
        "published_at": publication.get("published_at"),
        "nodes": [{**item(key), "depth": level} for key, level in levels.items()],
        "links": [
            {"source": reader_id(a), "target": reader_id(b)}
            for a, b in sorted(edges)
            if a in levels and b in levels
        ],
        "limited": len(first) > 24 or len(second) > 24,
    }
