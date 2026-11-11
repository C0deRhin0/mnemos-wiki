"""Canonical Wiki identifiers and metadata shared by editor and retrieval."""


def note_provenance(note_id, note_type):
    if note_id.startswith("owner/"):
        return "owner-authored"
    if note_type in {"session", "cron-archive", "memory"}:
        return "source-record"
    return "generated-summary"


def make_note_identity(note_id, note_type, revision, updated, *, organization=None, space=None):
    owner = note_id.startswith("owner/")
    web_id = "owner:" + note_id[6:] if owner else "generated:" + note_id
    origin = "owner" if owner else "generated"
    if space is None:
        state = organization or {}
        from space_tree import catalog, location, breadcrumb, ancestor_ids

        if "names" not in state:
            state = catalog(state)
        space_id = location(web_id, state)
        space = {
            "space_id": space_id,
            "space_name": breadcrumb(space_id, state),
            "space_tags": ["space:" + key for key in reversed(list(ancestor_ids(space_id, state)))],
        }
    return {
        "id": note_id,
        "web_id": web_id,
        "type": note_type or "note",
        "origin": origin,
        "provenance": note_provenance(note_id, note_type),
        "revision": revision,
        "updated": updated,
        "space": space,
    }


# The same vocabulary classifies records from every producer, independently of space grants.
CATEGORIES = {
    "ideas": "Idea Inbox",
    "blueprints": "Blueprints",
    "research": "Research",
    "projects": "Projects",
    "decisions": "Design rationale",
    "documents": "Documents",
    "sessions": "Conversations",
    "entities": "People & entities",
    "queries": "Queries",
    "cron-archives": "Cron archives",
    "memory": "Memory",
    "index": "Indexes",
    "notes": "Notes",
}


def knowledge_category(ident, body=""):
    parts = ident.removeprefix("generated:").removeprefix("owner:").split("/")
    if parts[0] == "_sections" and len(parts) > 1:
        parts = parts[1:]
    if parts[:2] == ["projects", "idea-inbox"]:
        return "ideas"
    if parts[:2] == ["projects", "blueprints"]:
        return "blueprints"
    if parts[0] in CATEGORIES:
        return parts[0]
    if ident.startswith(("owner/", "owner:")):
        for line in body.splitlines()[:5]:
            if (
                line.startswith("Wiki category: ")
                and line.removeprefix("Wiki category: ") in CATEGORIES
            ):
                return line.removeprefix("Wiki category: ")
    return "notes"


def conversation_sources(body):
    """Read visible citation records from evidence sections of the effective Markdown."""
    import re

    pattern = (
        r"^- \[(\d+)\] ([\w.-]+) · ([\w-]+) · ([\w-]+) · source `([0-9a-f]{64})`"
        r" · turn `([^`\n]+)` · conversation `([0-9a-f]{64})` · (.+)$"
    )
    result = []
    section = False
    fence = None
    for line in body.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = None
            continue
        if fence:
            continue
        if line.startswith("#"):
            section = line == "## Evidence"
        if section and (m := re.fullmatch(pattern, line)):
            result.append(
                dict(
                    zip(
                        (
                            "claim",
                            "provider",
                            "role",
                            "branch",
                            "version",
                            "turn",
                            "conversation_id",
                            "title",
                        ),
                        m.groups(),
                    )
                )
            )
    return result


def category_for(ident, body, organization):
    if ident.startswith(("owner:", "generated:")):
        web = ident
    else:
        web = "owner:" + ident[6:] if ident.startswith("owner/") else "generated:" + ident
    override = organization.get("labels", {}).get(web, {}).get("category")
    return override if override in CATEGORIES else knowledge_category(ident, body)


def session_reference(ident, title, frontmatter=None):
    """Identify an existing Generated session page even when turn citations predate intake."""
    import hashlib
    import json

    meta = frontmatter or {}
    ext = meta.get("source_session_id")
    profile = meta.get("source_profile")
    parts = (
        ["hermes", profile, ext, "native"] if profile and ext else ["legacy-wiki-session", ident]
    )
    handle = hashlib.sha256(
        json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return {
        "provider": "hermes",
        "title": title,
        "conversation_id": handle,
        "granularity": "session",
    }


def citation_fingerprints(body):
    import hashlib
    import json
    import re

    # Ambiguous or edited claim numbering cannot attest two different statements.
    statements = {}
    for match in re.finditer(r"(?m)^- \*\*[^\n]+?\*\* — [^\n]+ \[(\d+)\]$", body):
        number = match[1]
        statements[number] = None if number in statements else match[0]
    for ref in conversation_sources(body):
        statement = statements.get(ref["claim"])
        if statement:
            payload = json.dumps(
                [statement, ref], ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            yield hashlib.sha256(payload.encode()).hexdigest(), ref


def receipt_path(runtime, ident):
    import re
    import hashlib

    if re.fullmatch(r"owner/[a-f0-9]{32}", ident):
        key = ident[6:]
    elif (
        editable_shared(ident)
        and re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", ident)
        and ".." not in ident.split("/")
    ):
        key = "generated-" + hashlib.sha256(ident.encode()).hexdigest()
    else:
        raise ValueError("Invalid citation destination")
    return runtime / "editor-organization" / "source-receipts" / (key + ".json")


def contribution_directory(runtime, ident):
    return receipt_path(runtime, ident).with_suffix("")


def verified_sources(runtime, ident, body):
    import hashlib
    import json

    if not ident.startswith("owner/") and not editable_shared(ident):
        return []
    result = []
    path = receipt_path(runtime, ident)
    if " · conversation `" in body and path.is_file():
        registered = set(json.loads(path.read_text()))
        result.extend(ref for key, ref in citation_fingerprints(body) if key in registered)
    directory = contribution_directory(runtime, ident)
    if not directory.is_dir():
        return result
    body_hash = hashlib.sha256(body.encode()).hexdigest()
    for path in sorted(directory.glob("*.json")):
        try:
            entry = json.loads(path.read_text())
            if entry["saved_revision"] is None and entry["result_body_hash"] != body_hash:
                continue
            # Keep a citation if its reviewed statement still exists as a complete line.
            for claim in entry["claims"]:
                if "\n" + claim["line"] + "\n" in "\n" + body.rstrip() + "\n":
                    ref = {**claim["source"], "statement": claim["line"].removeprefix("- ")}
                    if ref not in result:
                        result.append(ref)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return result


def snapshot_file(runtime, note, version):
    import re

    if not re.fullmatch(r"owner/[0-9a-f]{32}", note) or not re.fullmatch(r"[0-9a-f]{64}", version):
        raise ValueError("Invalid checkpoint reference")
    return (
        runtime
        / "editor-organization"
        / "approved-conversations"
        / note[6:]
        / (version + ".sqlite")
    )


def current_checkpoint(runtime, note, body, refs):
    import json
    import re

    header = re.search(r"^<!-- mnemos-snapshot (\{[^\n]+\}) -->$", body, re.M)
    if not note.startswith("owner/") or not header:
        return None
    try:
        meta = json.loads(header[1])
        if not any(
            r.get("conversation_id") == meta["conversation_id"]
            and r.get("version") == meta["version"]
            for r in refs
        ):
            return None
        return (
            meta
            if meta.get("content_policy") == "reviewed-claims"
            or snapshot_file(runtime, note, meta["version"]).is_file()
            else None
        )
    except (ValueError, KeyError, TypeError):
        return None


def checkpoint_page(runtime, note, version, position=0, offset=0):
    import json
    import sqlite3
    from contextlib import closing

    if type(position) is not int or type(offset) is not int or position < 0 or offset < 0:
        raise ValueError("Invalid transcript cursor")
    path = snapshot_file(runtime, note, version)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        records = []
        remaining = 12000
        next_cursor = None
        for index, meta, size in con.execute(
            "SELECT position,metadata,length(text) FROM turns WHERE position>=? ORDER BY position LIMIT 21",
            (position,),
        ):
            begin = offset if index == position else 0
            if begin > size:
                raise ValueError("Invalid transcript offset")
            if not remaining or len(records) == 20:
                next_cursor = [index, begin]
                break
            text = con.execute(
                "SELECT substr(text,?,?) FROM turns WHERE position=?", (begin + 1, remaining, index)
            ).fetchone()[0]
            records.append({**json.loads(meta), "text": text})
            remaining -= len(text)
            if begin + len(text) < size:
                next_cursor = [index, begin + len(text)]
                break
        return {"version": version, "turns": records, "next": next_cursor}


def editable_shared(ident):
    """Editable curated knowledge; source-backed mirrors use their canonical editor."""
    from space_tree import original, protected, canonical_target
    import re

    path = ident.removeprefix("generated:")
    if not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", path) or any(
        p in {".", ".."} for p in path.split("/")
    ):
        return False
    source = original(ident)
    if protected(ident) or canonical_target(ident):
        return False
    return "/" in source and source.split("/")[0] in {
        "sessions",
        "cron-archives",
        "documents",
        "projects",
        "entities",
        "queries",
        "decisions",
        "research",
    }
