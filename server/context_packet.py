"""Budgeted, reproducible context from current, independently eligible Wiki notes."""

import json
import re

from note_identity import make_note_identity


def encoded_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def load_organization(root):
    path = root / "runtime/editor-organization/spaces.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state.get("spaces"), dict) or not isinstance(state.get("assignments"), dict):
        raise ValueError("Organization unavailable")
    return state


RELATION = re.compile(
    r"^- (supports|depends on|contradicts|supersedes|related to) \[\[([^\]\n]+)\]\] — (.+)$", re.M
)


def assertions(note):
    if note["origin"] != "owner":
        return {}
    result = {}
    section = False
    fence = None
    for line in note["text"].splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            continue
        if fence:
            continue
        if re.match(r"^#{1,2} ", line):
            section = line == "## Connections"
        match = RELATION.fullmatch(line) if section else None
        if match and match[2] in note["links"]:
            result.setdefault(match[2], []).append((match[1], match[3]))
    return result


def context_packet(db, request, document, organization, semantic=None):
    query = request.get("query", "")
    anchor = request.get("document_id")
    limit = request.get("budget_bytes", 4500)
    if type(limit) is not int or not 1024 <= limit <= 16000:
        raise ValueError("Invalid byte budget")
    if not isinstance(query, str) or len(query) > 200:
        raise ValueError("Invalid query")
    words = list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))
    if len(words) > 20 or (not words and not anchor):
        raise ValueError("Provide a topic or note ID")

    spaces = {"generated": "Generated", "personal": "My notes", **organization["spaces"]}
    selected = request.get("spaces") or []
    if (
        not isinstance(selected, list)
        or len(selected) > 16
        or any(s not in spaces for s in selected)
    ):
        raise ValueError("Unknown space")
    labels = organization.get("labels", {})

    def identity(ident):
        return make_note_identity(ident, None, None, None, organization=organization)

    def in_scope(ident):
        return not selected or identity(ident)["space"]["space_id"] in selected

    semantic_chunks = {}

    def ranked_ids():
        if anchor:
            if not in_scope(anchor) or document(anchor) is None:
                raise ValueError("Unavailable")
            yield anchor
        if not words:
            return
        for ident, metadata in sorted(labels.items()):
            values = metadata.get("aliases", []) + metadata.get("tags", [])
            if any(query.strip().casefold() == v.casefold() for v in values):
                if ident.startswith(("owner:", "generated:")):
                    yield "owner/" + ident[6:] if ident.startswith("owner:") else ident[10:]
        match = " OR ".join('"' + word + '"' for word in words)
        rows = db.execute(
            """SELECT id FROM notes_fts WHERE notes_fts MATCH ?
                             ORDER BY bm25(notes_fts,0,8,3,2,1),id""",
            (match,),
        )
        lexical = (row[0] for row in rows)
        natural = sum(len(w) >= 2 and w.isalpha() for w in words) >= 2
        if semantic is None or not natural:
            yield from lexical
            return
        neighbors = semantic(query, in_scope)
        # A weak semantic neighbor alone is insufficient evidence for an unrelated question.
        from itertools import islice

        # A broad OR query can match an incidental word anywhere in a long archive.
        # When the encoder also finds no strong neighbor, require two content terms.
        stop = {
            "a",
            "an",
            "in",
            "of",
            "the",
            "to",
            "this",
            "for",
            "and",
            "is",
            "it",
            "how",
            "does",
            "are",
            "with",
            "on",
            "can",
            "was",
            "by",
            "our",
            "we",
            "what",
            "i",
        }
        terms = [w for w in words if w not in stop and len(w) > 1]
        if neighbors and neighbors[0][1] < 0.62 and len(terms) >= 3:
            terms_re = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.I)

            def enough_overlap(ident):
                if not in_scope(ident):
                    return False
                row = db.execute("SELECT title,body FROM notes WHERE id=?", (ident,)).fetchone()
                return row is not None and len(set(terms_re.findall(" ".join(row).casefold()))) >= 2

            lexical = filter(enough_overlap, lexical)
        lexical_head = list(islice((i for i in lexical if in_scope(i)), 48))
        semantic_head = []
        for ident, score, chunk in neighbors:
            if score >= 0.62:
                semantic_head.append(ident)
                if chunk:
                    semantic_chunks[ident] = chunk
        # Preserve named/title lookups, then interleave both independent rankings.
        exact = db.execute(
            "SELECT id FROM notes WHERE title=? COLLATE NOCASE ORDER BY id", (query.strip(),)
        )
        yield from (row[0] for row in exact)
        for i in range(max(len(lexical_head), len(semantic_head))):
            if i < len(semantic_head):
                yield semantic_head[i]
            if i < len(lexical_head):
                yield lexical_head[i]
        yield from lexical

    def passage(note, width):
        text = note["text"]
        # Require an exact position in the qualified revision before using an indexed passage.
        chunks = db.execute(
            "SELECT body,heading_path,id FROM compiled_chunks WHERE note_id=? ORDER BY ordinal",
            (note["id"],),
        )
        best = None
        for body, heading, chunk_id in chunks:
            offset = text.find(body)
            if not body or offset < 0 or heading.split(" > ")[-1] not in text:
                continue
            if re.fullmatch(r"Wiki category: [a-z-]+", body.strip()):
                continue
            folded = body.casefold()
            score = sum(2 * (word in folded) + (word in heading.casefold()) for word in words)
            if chunk_id == semantic_chunks.get(note["id"]):
                score += 2 * len(words)
            if best is None or score > best[0]:
                best = (score, body, offset, heading)
        _, body, start, heading = best or (0, text, 0, note["title"])
        hit = re.search("|".join(map(re.escape, words)), body, re.I) if words else None
        shift = max(0, hit.start() - width // 4) if hit else 0
        start += shift
        return {"heading": heading[:200], "offset": start, "text": body[shift : shift + width]}

    def qualifications(note):
        ident = note["id"]
        incoming = db.execute("SELECT backlinks_json FROM notes WHERE id=?", (ident,)).fetchone()
        results = set()
        for other in set(json.loads(incoming[0])) | set(assertions(note)):
            if not in_scope(other) or (
                not selected and identity(other)["space"] != identity(ident)["space"]
            ):
                continue
            if not other.startswith("owner/") and other not in assertions(note):
                continue
            neighbor = document(other)
            if not neighbor:
                continue
            for relation, _ in assertions(neighbor).get(ident, []):
                if relation in {"supersedes", "contradicts"}:
                    results.add(
                        ("superseded by" if relation == "supersedes" else "disputed by", other)
                    )
            if any(rel == "contradicts" for rel, _ in assertions(note).get(other, [])):
                results.add(("disputes", other))
        return sorted(results)

    result = {"sources": [], "links": []}
    notes = {}
    seen = set()
    for ident in ranked_ids():
        if ident in seen or not in_scope(ident):
            continue
        seen.add(ident)
        note = document(ident)
        if note is None:
            continue
        item = {key: note[key] for key in ("id", "title", "revision", "url", "updated")}
        item.update(identity(ident)["space"])
        if "category" in note:
            item["category"] = note["category"]
        if note.get("checkpoint"):
            item["session_status"] = note["checkpoint"]["status"]
            item["session_version"] = note["checkpoint"]["version"]
        if note.get("conversation_sources"):
            # Full claim-level citations are available from get_sources for this ID.
            item["conversation_source_count"] = len(note["conversation_sources"])
        cautions = qualifications(note)
        if cautions:
            item["qualifications"] = [
                {"relation": rel, "id": target} for rel, target in cautions[:3]
            ]
            item["qualification_count"] = len(cautions)
        item["provenance"] = make_note_identity(ident, note["type"], None, None)["provenance"]
        item.update(passage(note, min(1200, limit // 5)))
        if (
            "## Handoff" in note["text"]
            and "## Evidence" in note["text"]
            and note["origin"] == "owner"
        ):
            item["provenance"] = "owner-reviewed handoff"
        result["sources"].append(item)
        while encoded_size(result) > limit and len(item["text"]) > 64:
            item["text"] = item["text"][: len(item["text"]) // 2]
        if encoded_size(result) > limit:
            result["sources"].pop()
            break
        notes[ident] = note
        if len(notes) == 4 or anchor:
            break

    # Present actual Wiki links in either direction. Cross-space expansion requires
    # the caller to select both spaces explicitly, including when an anchor is given.
    edges = set()
    for ident, note in notes.items():
        incoming = db.execute("SELECT backlinks_json FROM notes WHERE id=?", (ident,)).fetchone()
        candidates = [(v, True) for v in note["links"]] + [
            (v, False) for v in json.loads(incoming[0])
        ]
        # Owner-authored corrections get a chance before large archival hubs exhaust the budget.
        candidates.sort(key=lambda pair: (not pair[0].startswith("owner/"), not pair[1]))
        for other, outgoing in candidates:
            edge = (ident, other) if outgoing else (other, ident)
            if edge in edges or other == ident or not in_scope(other):
                continue
            target_space = identity(other)["space"]["space_id"]
            if target_space != identity(ident)["space"]["space_id"] and not selected:
                continue
            neighbor = document(other)
            if neighbor is None or (not outgoing and ident not in neighbor["links"]):
                continue
            edges.add(edge)
            item = {
                "from": edge[0],
                "to": edge[1],
                "neighbor_title": neighbor["title"],
                "neighbor_revision": neighbor["revision"],
                "neighbor_space": target_space,
            }
            author = note if outgoing else neighbor
            if author["origin"] == "owner":
                reviewed = assertions(author).get(edge[1], [])
                if reviewed:
                    item.update(relation=reviewed[0][0], reason=reviewed[0][1][:300])
            if other not in notes:
                snippet = passage(neighbor, min(240, limit // 12))
                item["neighbor_passage"] = {"offset": snippet["offset"], "text": snippet["text"]}
            result["links"].append(item)
            if encoded_size(result) > limit and "neighbor_passage" in item:
                del item["neighbor_passage"]
            if encoded_size(result) > limit:
                result["links"].pop()
                return result
            if len(edges) == 6:
                return result
    return result


def context_response(db, request, document, organization, semantic=None):
    detail = request.get("detail", "full")
    if detail not in ("full", "brief"):
        raise ValueError("Choose brief or full context")
    packet = context_packet(db, request, document, organization, semantic)
    if detail == "brief":
        # Project the same ranked evidence after selection. Spending the savings
        # on lower-ranked passages would defeat the caller's purpose.
        for source in packet["sources"]:
            for key in ("heading", "space_name", "url", "updated"):
                source.pop(key, None)
        for edge in packet["links"]:
            edge.pop("neighbor_title", None)
    return packet


def related_notes(db, request, document, organization, allowed_spaces):
    """Rank current, approved compiled pages using the publisher's existing local embeddings."""
    import math
    import struct

    anchor = document(request.get("document_id"))
    if not anchor:
        raise ValueError("Unavailable anchor")

    def space(ident):
        return make_note_identity(ident, None, None, None, organization=organization)["space"][
            "space_id"
        ]

    origin = space(anchor["id"])
    selected = request.get("spaces") or [origin]
    if (
        not isinstance(selected, list)
        or origin not in selected
        or any(s not in allowed_spaces for s in selected)
    ):
        raise ValueError("Select the origin and permitted destination spaces")
    limit = request.get("limit", 4)
    if type(limit) is not int or not 1 <= limit <= 8:
        raise ValueError("Use 1 to 8 neighbors")
    sql = """SELECT e.item_id,e.model,e.dim,e.vector FROM embeddings e JOIN notes n ON n.id=e.item_id
             WHERE e.item_kind='compiled_page' AND e.content_hash=n.content_hash"""
    row = db.execute(sql + " AND e.item_id=?", (anchor["id"],)).fetchone()

    def vector(dim, blob):
        if not 1 <= dim <= 4096 or len(blob) != dim * 4:
            raise ValueError("Invalid embedding")
        values = struct.unpack(f"<{dim}f", blob)
        norm = math.sqrt(sum(x * x for x in values))
        return [x / norm for x in values] if math.isfinite(norm) and norm > 0 else []

    if not row:
        return {
            "anchor": anchor["id"],
            "revision": anchor["revision"],
            "status": "embedding_pending",
            "results": [],
        }
    base = vector(row[2], row[3])
    ranked = []
    for ident, model, dim, blob in db.execute(sql + " AND e.model=? AND e.dim=?", (row[1], row[2])):
        if ident == anchor["id"] or space(ident) not in selected:
            continue
        other = vector(dim, blob)
        score = sum(a * b for a, b in zip(base, other))
        if base and other and score > 0:
            ranked.append((-score, ident))
    results = []
    for negative, ident in sorted(ranked):
        note = document(ident)
        if not note:
            continue
        explicit = ident in anchor["links"] or anchor["id"] in note["links"]
        results.append(
            {
                "id": ident,
                "title": note["title"],
                "space": space(ident),
                "url": note["url"],
                "revision": note["revision"],
                "similarity": round(-negative, 4),
                "basis": "wiki link and text similarity" if explicit else "text similarity only",
            }
        )
        if len(results) == limit:
            break
    return {
        "anchor": anchor["id"],
        "revision": anchor["revision"],
        "model": row[1],
        "status": "ready",
        "results": results,
    }
