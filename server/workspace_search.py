"""Rank compiled Wiki pages and current owner notes for the private browser."""

from __future__ import annotations

import re
from space_tree import ancestor_ids, location, retrieval_scope, note_in_trash

TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def excerpt(body, terms, width=210):
    body = re.sub(r"!?(?<!\[)\[([^\]\n]+)\]\([^\s\n)]+\)", r"\1", body)
    body = re.sub(
        r"\[\[([^\[\]\n|]+)(?:\|([^\[\]\n]+))?\]\]",
        lambda link: link[2] or link[1].split("#", 1)[0].split("/")[-1],
        body,
    )
    body = re.sub(r"(?m)^\s{0,3}(?:#{1,6}|>|[-+*]|\d+[.)])\s+", "", body)
    body = re.sub(r"(?m)^\s*(?:`{3,}|~{3,})[^\n]*$", "", body)
    body = re.sub(r"(?m)^\s*\|?[|:\- ]{3,}\|?\s*$", "", body)
    body = re.sub(r"(?<!\w)(\*\*|__|~~)([^\n]+?)\1(?!\w)", r"\2", body)
    body = re.sub(r"(?<!`)`([^`\n]+)`(?!`)", r"\1", body)
    text = " ".join(body.replace(" | ", " · ").split())
    match = (
        re.search("|".join(re.escape(term) for term in terms), text, re.IGNORECASE)
        if terms
        else None
    )
    start = max(0, match.start() - 55) if match else 0
    end = start + width
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def search_compiled(
    db,
    query,
    assignments,
    owner_notes,
    *,
    space="",
    kind="",
    source="",
    limit=30,
    labels=None,
    organization=None,
):
    terms = TOKEN.findall(query.casefold())[:12]
    if not terms:
        return []
    exact = " ".join(query.casefold().split())
    match = " AND ".join(f'"{term}"' for term in terms)
    results = []
    labels = labels or {}
    seen = set()

    def aliases_for(note_id):
        return labels.get(note_id, {}).get("aliases", [])

    def alias_matches(note_id):
        return [
            alias
            for alias in aliases_for(note_id)
            if all(term in alias.casefold() for term in terms)
        ]

    def append(note_id, title, note_type, origin, searchable, preview, rank):
        if (
            not retrieval_scope(note_id, query=query, selected=(space,))
            or organization is not None
            and note_in_trash(note_id, organization)
        ):
            return
        default_space = "personal" if origin == "owner" else "generated"
        workspace = (
            location(note_id, organization)
            if organization is not None
            else assignments.get(note_id) or default_space
        )
        if (
            (space and space not in ancestor_ids(workspace, organization or {}))
            or (kind and kind != note_type)
            or (source and source != origin)
        ):
            return
        normalized = " ".join(title.casefold().split())
        aliases = alias_matches(note_id)
        exact_alias = next((alias for alias in aliases if alias.casefold() == exact), "")
        title_tier = (
            0
            if normalized == exact
            else 1
            if exact_alias
            else 2
            if all(term in normalized for term in terms)
            else 3
            if aliases
            else 4
        )
        seen.add(note_id)
        results.append(
            (
                (title_tier, rank, normalized, note_id),
                {
                    "id": note_id,
                    "title": title,
                    "type": note_type,
                    "source": origin,
                    "space": workspace,
                    "matched_alias": exact_alias or (aliases[0] if aliases else ""),
                },
                searchable or preview,
            )
        )

    if source != "owner":
        # Only compiled note rows are eligible. Never query raw evidence tables.
        for row in db.execute(
            """SELECT n.id, n.title, n.type, n.body,
                      snippet(notes_fts, 4, '', '', '…', 24) AS snippet,
                      bm25(notes_fts, 0, 8, 2, 2, 1) AS weight
                 FROM notes_fts JOIN notes n ON n.id = notes_fts.id
                WHERE notes_fts MATCH ?
                  AND substr(n.path, 1, 6) <> '_meta/'
                  AND substr(n.path, 1, 6) <> 'owner/'""",
            (match,),
        ):
            append(
                "generated:" + row["id"],
                row["title"],
                row["type"] or "note",
                "generated",
                row["body"],
                row["snippet"],
                row["weight"],
            )

        for note_id in labels:
            if (
                not note_id.startswith("generated:")
                or note_id in seen
                or not alias_matches(note_id)
            ):
                continue
            row = db.execute(
                """SELECT id,title,type,body FROM notes WHERE id=?
                AND substr(path, 1, 6) NOT IN ('owner/', '_meta/')""",
                (note_id[10:],),
            ).fetchone()
            if row:
                append(
                    note_id, row["title"], row["type"] or "note", "generated", row["body"], "", 0
                )

    if source != "generated":
        for note_id, title, body in owner_notes:
            folded = (title + "\n" + body).casefold()
            if all(term in folded for term in terms) or alias_matches(note_id):
                append(note_id, title, "note", "owner", body, "", 0)

    results.sort(key=lambda item: item[0])
    return [{**item, "snippet": excerpt(body, terms)} for _, item, body in results[:limit]]
