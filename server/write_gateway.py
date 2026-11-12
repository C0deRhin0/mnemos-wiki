"""Single-owner, preview-bound MCP operations on the canonical editor."""

from contextlib import contextmanager
import difflib
import hashlib
import json
import logging
import re
import secrets
import socket
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from checkpoints import checkpoint, checkpoint_id
from continuity import (
    DAILY_PROFILE,
    DAILY_SPACE,
    MARKDOWN_PROFILE,
    PROJECT_DOC_SECTIONS,
    PROJECT_PROFILE,
    build,
    check_claim_shape,
    checked_path,
    daily_visible,
    destination,
    project_role_notes,
    project_section_coverage,
    publish,
    wiki_url_document_id,
)
from editor_service import Editor as WikiEditor, ProtectedNote, WikiBusy
from owner_store import Conflict, Invalid
from project_doc_standard import MAINTAINER_REVIEW, PROJECT_MAX_CLAIMS
from project_source import take_rendered_source
from intake import database, digest, identity, import_file
from note_identity import editable_shared
from wiki_standards import STANDARDS, TODO_SPACE, writing_profile
from wiki_uploads import prepare_upload, receive_upload, upload_status
from wiki_todos import create_todo, list_todos
from space_tree import (
    PROJECTS,
    PROJECT_BRANCHES,
    PROJECT_BUCKETS,
    ancestor_ids,
    breadcrumb,
    retrieval_scope,
    slug,
)

MAX_REQUEST = 262144
INLINE_CHANGE_LINK = re.compile(r"\[([^\[\]\n|]+)\]\(change:([a-zA-Z0-9_-]{1,48})\)")


class Editor(WikiEditor):
    """The single-threaded writer may nest mutations inside one rebuild lock."""

    _rebuild_locked = False

    @contextmanager
    def rebuild_lock(self):
        if self._rebuild_locked:
            yield
            return
        with super().rebuild_lock():
            self._rebuild_locked = True
            try:
                yield
            finally:
                self._rebuild_locked = False


class ProjectValidationError(ValueError):
    def __init__(
        self, message, *, stage="request", field=None, note=None, code="validation_failed"
    ):
        super().__init__(message)
        action = (
            "fetch_current_revision_and_merge"
            if code == "stale_revision"
            else "correct_and_resubmit"
        )
        self.diagnostic = {"code": code, "stage": stage, "next_action": action, "retryable": False}
        if field is not None:
            self.diagnostic["field"] = field
        if note is not None:
            self.diagnostic["note_key"] = note


def project_error(error, *, stage="request", field=None, note=None):
    if isinstance(error, ProjectValidationError):
        return error.diagnostic
    detail = {
        "stage": stage,
        "code": "validation_failed",
        "next_action": "correct_and_resubmit",
        "retryable": False,
    }
    if isinstance(error, Conflict):
        detail.update(code="stale_revision", next_action="fetch_current_revision_and_merge")
    elif isinstance(error, ProtectedNote):
        detail.update(code="protected_note", next_action="choose_editable_destination_or_ask_owner")
    if field is not None:
        detail["field"] = field
    if note is not None:
        detail["note_key"] = note
    return detail


@contextmanager
def project_step(stage, field=None, note=None):
    try:
        yield
    except ProjectValidationError:
        raise
    except (Conflict, ProtectedNote):
        raise
    except (ValueError, Invalid) as error:
        raise ProjectValidationError(str(error), stage=stage, field=field, note=note) from error


def check_project_request(spec):
    for name in ("title", "provider", "session_id"):
        if not isinstance(spec.get(name), str) or not spec[name].strip():
            raise ProjectValidationError(f"Supply a nonempty {name}.", field=name)
    if spec.get("coverage") not in ("partial context", "visible conversation"):
        raise ProjectValidationError(
            "Use partial context for excerpts or visible conversation for all visible turns.",
            stage="source",
            field="coverage",
        )
    turns = spec.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ProjectValidationError(
            "Supply at least one source turn.", stage="source", field="turns"
        )
    seen = set()
    for i, turn in enumerate(turns, 1):
        prefix = f"turns[{i - 1}]"
        if not isinstance(turn, dict):
            raise ProjectValidationError(
                f"Source turn {i} must be an object.", stage="source", field=prefix
            )
        for field in ("id", "role", "text"):
            if not isinstance(turn.get(field), str) or not turn[field].strip():
                raise ProjectValidationError(
                    f"Source turn {i} needs a nonempty {field}.",
                    stage="source",
                    field=f"{prefix}.{field}",
                )
        if turn["role"] not in ("user", "assistant"):
            raise ProjectValidationError(
                f"Source turn {i} role must be user or assistant.",
                stage="source",
                field=f"{prefix}.role",
            )
        if turn["id"] in seen:
            raise ProjectValidationError(
                f"Source turn {i} has a duplicate id.", stage="source", field=f"{prefix}.id"
            )
        seen.add(turn["id"])
    changes = spec.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 8:
        raise ProjectValidationError(
            "Submit one to eight project changes per request.", field="changes"
        )
    for i, change in enumerate(changes):
        prefix = f"changes[{i}]"
        if not isinstance(change, dict):
            raise ProjectValidationError(
                "Each change must be an object.", stage="note", field=prefix
            )
        for field in ("key", "mode", "title"):
            if not isinstance(change.get(field), str) or not change[field].strip():
                raise ProjectValidationError(
                    f"Change {i + 1} needs a nonempty {field}.",
                    stage="note",
                    field=f"{prefix}.{field}",
                )
        for name in ("document_role", "project_section", "document_id", "markdown"):
            if name in change and not isinstance(change[name], str):
                raise ProjectValidationError(
                    f"Change {i + 1}: {name} must be a string.",
                    stage="note",
                    field=f"{prefix}.{name}",
                )
        if "links" in change:
            links = change["links"]
            if not isinstance(links, list):
                raise ProjectValidationError(
                    "links must be an array.", stage="links", field=f"{prefix}.links"
                )
            for j, link in enumerate(links):
                if not isinstance(link, dict) or any(
                    not isinstance(link.get(k), str) or not link[k].strip()
                    for k in ("target", "relation", "reason")
                ):
                    raise ProjectValidationError(
                        "Each link needs a target, relation and reason.",
                        stage="links",
                        field=f"{prefix}.links[{j}]",
                    )


def resolve_inline_change_links(markdown, earlier, dependencies):
    def replace(match):
        label, key = match.groups()
        if key not in earlier:
            raise ValueError("An inline change link must point to an earlier change key.")
        if key not in dependencies:
            dependencies.append(key)
        return f"[[{earlier[key]}|{label}]]"

    result = INLINE_CHANGE_LINK.sub(replace, markdown)
    if "](change:" in result:
        raise ValueError("Use [label](change:KEY) or the reviewed links field.")
    return result


def candidates(editor, query, space=""):
    tree = editor.workspaces.catalog()
    if space:
        checked_path(editor, space)
    query = query.strip()
    if query.startswith("https://"):
        ident = wiki_url_document_id(query)
        if not ident:
            raise ValueError("Use a canonical Wiki note link or its document ID.")
        query = ident
    term = query.casefold().strip()
    if not term:
        raise ValueError("Supply a note title, alias, tag, ID or breadcrumb.")
    matches = []
    for item in editor.listing()["notes"]:
        key = item["id"]
        ident = "owner/" + key[6:] if key.startswith("owner:") else key.removeprefix("generated:")
        where = item["workspace"]
        if space and space not in ancestor_ids(where, tree):
            continue
        if not retrieval_scope(
            ident, query=query, selected=[space], anchor=ident if term in (key, ident) else None
        ):
            continue
        path = breadcrumb(where, tree)
        names = [
            item["title"],
            key,
            ident,
            path + " / " + item["title"],
            *item["aliases"],
            *item["tags"],
        ]
        names = [name.casefold() for name in names]
        exact = term in names
        if not exact and not any(term in name for name in names):
            continue
        matches.append(
            (
                0 if exact else 1,
                item["title"],
                ident,
                {
                    "document_id": ident,
                    "title": item["title"],
                    "space_id": where,
                    "breadcrumb": path,
                    "lock": item["lock"],
                    "eligible_target": not item["lock"]
                    and not item.get("read_only")
                    and (key.startswith("owner:") or editable_shared(ident)),
                },
            )
        )
    matches.sort()
    return {"total": len(matches), "candidates": [row[-1] for row in matches[:25]]}


def stage_source(db, spec, space):
    data = {
        "schema": "mnemos.conversation/1",
        "provider": spec["provider"],
        "session_id": spec["session_id"],
        "title": spec["title"],
        "coverage": spec["coverage"],
        "turns": spec["turns"],
    }
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "source.json"
        path.write_text(json.dumps(data))
        return import_file(
            db, path, "owner", space, data["provider"], "portable", data["session_id"]
        )


def require_project_destination(space, mode):
    if mode == "create" and space in {PROJECTS, *PROJECT_BUCKETS}:
        raise ValueError(
            "Choose a dedicated project space. To create or move it with its notes, use preview_wiki_batch with project."
        )


def prepare(db, editor, spec, entry, *, create_id=None, planned_targets=(), organization=None):
    space = spec["space_id"]
    mode = spec["mode"]
    require_project_destination(space, mode)
    path = checked_path(editor, space, organization=organization)
    policy = writing_profile(path[0])
    if policy == "standards":
        raise ValueError("Standards notes are generated from their backend definitions.")
    if TODO_SPACE in path[0]:
        raise ValueError("Use add_wiki_todo for direct, standalone To Do capture.")
    structured = "markdown" in spec
    project = structured and PROJECTS in path[0] and organization is not None
    if structured and PROJECTS in path[0] and not project:
        raise ProjectValidationError(
            "Use the project workflow for structured Project documentation.",
            stage="destination",
            field="space_id",
        )
    if mode == "create" and PROJECTS in path[0] and not project:
        raise ValueError("New project documents require structured Markdown in a project batch.")
    claims = [{**c, "version": entry["version"]} for c in spec["claims"]]
    packet = {
        "title": spec["title"],
        "space": space,
        "claims": claims,
        "links": spec.get("links", []),
    }
    original = ""
    reviewed_source = {}
    if mode in ("create", "append", "revise"):
        packet["source_storage"] = "backend"
        if spec.get("layout"):
            packet["layout"] = spec["layout"]
        if spec.get("section"):
            packet["section"] = spec["section"]
    if project:
        if mode not in ("create", "revise") or "layout" in packet or "section" in packet:
            raise ValueError(
                "Structured Markdown uses create or revise, without layout or section."
            )
        packet.update(
            markdown=spec["markdown"],
            document_role=spec["document_role"],
            section_map=spec.get("section_map"),
            render_profile=PROJECT_PROFILE,
        )
        if spec["document_role"] == "blueprint":
            if not spec.get("project_source"):
                raise ValueError(
                    "Confirm whether a repository exists, then supply project_source for the blueprint."
                )
            packet["project_source"] = spec["project_source"]
        elif "project_source" in spec:
            raise ValueError("Put the project source handoff on its blueprint.")
    elif structured:
        if policy != "wiki-writing":
            raise ProjectValidationError(
                "Use the destination's own write workflow.", stage="destination", field="space_id"
            )
        if mode not in ("create", "append") or "layout" in packet or "section" in packet:
            raise ProjectValidationError(
                "Standalone Markdown uses create or append without layout or section.", field="mode"
            )
        for index, claim in enumerate(spec["claims"]):
            with project_step("claims", f"claims[{index}]"):
                check_claim_shape(claim, structured=True)
        packet.update(markdown=spec["markdown"], render_profile=MARKDOWN_PROFILE)
    if space == DAILY_SPACE:
        if mode == "checkpoint":
            raise ValueError(
                "Dated Daily activity uses create or append. Use the activity date in the title and provide evidence for that date."
            )
        packet["render_profile"] = DAILY_PROFILE
    if mode in ("append", "revise"):
        ident = spec["document_id"]
        if mode == "revise" and (not project or not re.fullmatch(r"owner/[a-f0-9]{32}", ident)):
            raise ValueError("Revise uses structured Markdown and an exact owner note ID.")
        note, _, _ = destination(editor, ident)
        expected = spec.get("expected_revision")
        body_revision = hashlib.sha256(note["markdown"].lstrip("\n").encode()).hexdigest()
        if expected and expected not in (note["revision"], body_revision):
            raise ProjectValidationError(
                "The note changed. Fetch the current Wiki revision and review the append again.",
                stage="revision",
                field="expected_revision",
                code="stale_revision",
            )
        original = note["markdown"]
        packet.update(target=ident, target_revision=note["revision"])
        fragment = build(
            db,
            packet,
            editor,
            planned_targets=planned_targets,
            organization=organization,
            reviewed_source=reviewed_source,
        )
        updated = fragment if project else original.rstrip() + "\n\n" + fragment
    elif mode == "create" and create_id:
        packet.update(
            create_id=create_id, category="notes" if space == DAILY_SPACE else spec["category"]
        )
        ident = "owner/" + create_id
        updated = build(
            db,
            packet,
            editor,
            planned_targets=planned_targets,
            organization=organization,
            reviewed_source=reviewed_source,
        )
    else:
        target = spec.get("document_id") or None
        ident = checkpoint_id(entry["conversation_id"], target)
        if target:
            packet["checkpoint_target"] = target
        exists = (editor.vault / (ident + ".md")).is_file()
        note = editor.notes.get(ident[6:]) if exists else {}
        original = note.get("markdown", "")
        packet.update(
            version=entry["version"],
            topic=spec["topic"],
            category=spec["category"],
            status=spec["status"],
            coverage=spec["coverage"],
            base_revision=note.get("revision"),
        )
        if spec.get("branch_change"):
            packet["branch_change"] = spec["branch_change"]
        if spec.get("files") is not None:
            packet["files"] = spec["files"]
        review = checkpoint(db, packet, editor, planned_targets=planned_targets)
        updated = review["review"]
    before, after = (
        (daily_visible(original), daily_visible(updated))
        if packet.get("render_profile") == DAILY_PROFILE
        else (original, updated)
    )
    diff = "\n".join(
        difflib.unified_diff(
            before.splitlines(), after.splitlines(), fromfile="before", tofile="after", lineterm=""
        )
    )
    target_title = next(
        (line[2:] for line in original.splitlines() if line.startswith("# ")), spec["title"]
    )
    details = {
        "action": "update" if original else "create",
        "target_title": target_title,
        "source_version": entry["version"],
        "coverage": spec["coverage"],
        "document_id": ident,
        "breadcrumb": path[1],
        "space_id": space,
        "diff": diff,
        "base_revision": packet.get("target_revision") or packet.get("base_revision"),
    }
    if packet.get("source_storage") == "backend":
        details["render_profile"] = packet.get("render_profile", "knowledge")
        details["claims"] = [
            {
                key: claim[key]
                for key in (
                    "status",
                    "statement",
                    "version",
                    "turn",
                    "source_file",
                    "source_locator",
                )
                if key in claim
            }
            for claim in claims
        ]
    if project:
        role = packet["document_role"]
        details["document_role"] = role
        review = spec.get("maintainer_review", {}) if role in MAINTAINER_REVIEW else None
        if role in MAINTAINER_REVIEW and review is None:
            review = {}
        with project_step("maintainer_review", "maintainer_review"):
            details["section_coverage"] = project_section_coverage(
                packet["markdown"],
                role,
                packet["section_map"],
                claims,
                source_kind=reviewed_source.get("kind"),
                maintainer_review=review,
            )
        if reviewed_source:
            details["project_source"] = reviewed_source
    return packet, path, details


def preview(db, editor, spec):
    mode = spec["mode"]
    if mode not in ("create", "append", "checkpoint"):
        raise ValueError("Choose create, append or checkpoint.")
    entry = stage_source(db, spec, spec["space_id"])
    create_id = (
        digest(["single-create", entry["version"], spec["space_id"], spec["title"]])[:32]
        if mode == "create"
        else None
    )
    field = "markdown" if "markdown" in spec else "claims"
    with project_step("note", field):
        packet, path, details = prepare(db, editor, spec, entry, create_id=create_id)
    proposal = digest([mode, packet, path])
    while db.execute(
        "SELECT 1 FROM mcp_previews WHERE id=? AND state='cancelled'", (proposal,)
    ).fetchone():
        proposal = digest([proposal, "new preview"])
    db.execute(
        "INSERT OR IGNORE INTO mcp_previews VALUES(?,?,?,?,?,NULL)",
        (proposal, mode, json.dumps(packet), json.dumps(path), "pending"),
    )
    status = db.execute("SELECT state FROM mcp_previews WHERE id=?", (proposal,)).fetchone()[0]
    details.update(proposal_id=proposal, state=status)
    db.execute(
        "INSERT OR IGNORE INTO mcp_preview_details(id,body) VALUES(?,?)",
        (proposal, json.dumps(details)),
    )
    return details


def normalize_owner_links(markdown):
    return re.sub(r"\[\[owner:([0-9a-f]{32})(?=[|#\]])", r"[[owner/\1", markdown)


def preserve_project_revision(old, draft):
    """Prevent direct capture from silently discarding existing authored content."""

    def substantive_lines(markdown):
        stripped = re.sub(r"<!--.*?-->", "", normalize_owner_links(markdown), flags=re.S)
        return {
            " ".join(line.split())
            for line in stripped.splitlines()
            if line.strip() and not re.match(r"^\s*#{1,6}\s", line)
        }

    if substantive_lines(old) - substantive_lines(draft):
        raise ValueError(
            "Revision removes existing project text. Fetch the exact current note, keep its body lines and add the new evidence. Use reviewed replacement only for intentional removals."
        )


def preview_batch(db, editor, spec, *, direct=False):
    changes = spec["changes"]
    project = spec.get("project")
    if project is not None:
        check_project_request(spec)
    minimum = 1
    if not isinstance(changes, list) or not minimum <= len(changes) <= 8:
        raise ValueError(f"Stage between {minimum} and eight changes.")
    source_space = spec["space_id"]
    organization = None
    project_plan = None
    if project is not None:
        if not isinstance(project, dict) or not {"name", "status"} <= set(project) <= {
            "name",
            "status",
            "space_id",
        }:
            raise ValueError("Supply a project name, status and optional existing space_id.")
        organization = editor.workspaces.read()
        name = project["name"]
        name_key = (slug(name) or name.strip().casefold()) if isinstance(name, str) else ""
        with project_step("destination", "project"):
            project_plan = editor.workspaces.plan_project(
                organization,
                name,
                project["status"],
                project.get("space_id", ""),
                digest(["project", name_key])[:32],
            )
        source_space = project_plan["id"]
    path = checked_path(editor, source_space, organization=organization)
    if project_plan:
        key = identity(spec["provider"], "owner", spec["session_id"], "portable")
        prior = db.execute(
            "SELECT domain FROM versions WHERE source_key=? LIMIT 1", (key,)
        ).fetchone()
        if prior:
            source_space = prior["domain"]
            checked_path(editor, source_space, organization=organization)
    with project_step("source", "turns"):
        entry = stage_source(db, spec, source_space)
    seed = (
        digest(["batch", entry["version"], changes, project_plan["id"]])
        if project_plan
        else digest(["batch", entry["version"], changes])
    )
    children = []
    id_by_key = {}
    core_roles = {}
    for change in changes:
        key = change["key"]
        mode = change["mode"]
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", key)
            or key in id_by_key
            or mode not in ("create", "append", "checkpoint", "revise")
        ):
            raise ValueError(
                "Use unique change keys and create, append, revise or checkpoint modes."
            )
        if project_plan:
            supplied = change.get("claims")
            limit = PROJECT_MAX_CLAIMS if "markdown" in change else 32
            if not isinstance(supplied, list):
                raise ProjectValidationError(
                    f"Note {key}: claims must be an array with 1–{limit} entries.",
                    stage="claims",
                    field="claims",
                    note=key,
                )
            if not 1 <= len(supplied) <= limit:
                raise ProjectValidationError(
                    f"Note {key}: received {len(supplied)} claims. Supply 1 to {limit} claims per note.",
                    stage="claims",
                    field="claims",
                    note=key,
                )
            for claim_index, claim in enumerate(supplied, 1):
                try:
                    check_claim_shape(claim, structured="markdown" in change)
                except ValueError as error:
                    raise ProjectValidationError(
                        f"Note {key}, claim {claim_index}: {error}",
                        stage="claims",
                        field=f"claims[{claim_index - 1}]",
                        note=key,
                    ) from error
        if not project_plan and mode == "revise":
            raise ValueError(
                "A full replacement requires the project batch option. Use append for a standalone note."
            )
        if project_plan and mode == "revise":
            ident = change.get("document_id", "")
            if not re.fullmatch(r"owner/[a-f0-9]{32}", ident):
                raise ValueError("Direct revision needs an existing owner note ID.")
            note = editor.notes.get(ident[6:])
            body_revision = hashlib.sha256(note["markdown"].lstrip("\n").encode()).hexdigest()
            if (direct or change.get("expected_revision")) and change.get(
                "expected_revision"
            ) not in (note["revision"], body_revision):
                raise ProjectValidationError(
                    f"{ident} changed. Current wiki_revision: {note['revision']}. Fetch this note and merge your changes into the current body.",
                    stage="revision",
                    field="expected_revision",
                    note=key,
                    code="stale_revision",
                )
            if not isinstance(change.get("markdown"), str):
                raise ValueError("Supply the full Markdown when revising a project note.")
            previous = note["markdown"]
            if change.get("document_role") == "blueprint":
                authored, old_source = take_rendered_source(previous)
                body, copied_source = take_rendered_source(change["markdown"])
                if old_source and copied_source == old_source:
                    change = {**change, "markdown": body}
                previous = authored
            if direct:
                with project_step("revision", "markdown", key):
                    preserve_project_revision(previous, change["markdown"])
        if mode == "create" and change.get("document_id"):
            raise ValueError("Create assigns its own canonical note ID.")
        dependencies = []
        links = []
        for link in change.get("links", []):
            target = link["target"]
            if target.startswith("change:"):
                ref = target[7:]
                if ref not in id_by_key:
                    raise ProjectValidationError(
                        f"Note {key}: change links must reference an earlier change.",
                        stage="links",
                        field="links.target",
                        note=key,
                    )
                target = id_by_key[ref]
                dependencies.append(ref)
            links.append({**link, "target": target})
        values = {
            "space_id": source_space,
            "coverage": spec["coverage"],
            "category": "notes",
            "status": "ongoing",
            "topic": [change["title"]],
            **change,
            "links": links,
        }
        if project_plan:
            role = change.get("document_role")
            if "markdown" in change and role not in PROJECT_DOC_SECTIONS:
                raise ValueError("Choose a known document_role for structured Markdown.")
            section = change.get("project_section", PROJECT_DOC_SECTIONS.get(role, "overview"))
            if role and section != PROJECT_DOC_SECTIONS.get(role):
                raise ProjectValidationError(
                    f"Note {key}: project_section must match the document_role.",
                    stage="destination",
                    field="project_section",
                    note=key,
                )
            if (
                mode not in ("create", "append", "revise")
                or section not in {"overview", *PROJECT_BRANCHES}
                or "space_id" in change
            ):
                raise ValueError(
                    "Project changes use create or append and a project_section (overview, documents, blueprints, research, questions or choices)."
                )
            if role in ("idea", "overview"):
                if "markdown" not in change or role in core_roles:
                    raise ValueError("Supply one structured Markdown change per core project role.")
                core_roles[role] = key
            project_id = project_plan["id"]
            values["space_id"] = project_id if section == "overview" else project_id + "/" + section
            if values["space_id"] != source_space:
                values["claims"] = [
                    {
                        "transfer_reason": "Include the selected evidence in the reviewed project documentation.",
                        **claim,
                    }
                    for claim in change["claims"]
                ]
            if "markdown" in values and isinstance(values["markdown"], str):
                clean_link = normalize_owner_links if direct else lambda markdown: markdown
                with project_step("links", "markdown", key):
                    values["markdown"] = clean_link(
                        resolve_inline_change_links(values["markdown"], id_by_key, dependencies)
                    )
                values["claims"] = [
                    {
                        **claim,
                        "statement": clean_link(
                            resolve_inline_change_links(claim["statement"], id_by_key, dependencies)
                        ),
                    }
                    if isinstance(claim.get("statement"), str)
                    else claim
                    for claim in values["claims"]
                ]
        if direct and mode == "create":
            where = values["space_id"]
            for note_key, assigned in organization["assignments"].items():
                if (
                    assigned != where
                    or not note_key.startswith("owner:")
                    or not (editor.vault / "owner" / (note_key[6:] + ".md")).is_file()
                ):
                    continue
                current = editor.notes.get(note_key[6:])["markdown"].splitlines()
                if (
                    current
                    and current[0].casefold().strip() == ("# " + values["title"]).casefold().strip()
                ):
                    raise ValueError(
                        f"A project note already uses this title. Fetch owner/{note_key[6:]} and revise it."
                    )
        # All changes cite the same privately staged source. Cross-space claims still require a reason.
        values["coverage"] = spec["coverage"]
        try:
            packet, location, details = prepare(
                db,
                editor,
                values,
                entry,
                create_id=digest([seed, key])[:32],
                planned_targets=tuple(id_by_key[ref] for ref in dependencies),
                organization=organization,
            )
        except ProjectValidationError as error:
            error.diagnostic.setdefault("note_key", key)
            raise
        except (ValueError, Invalid) as error:
            raise ProjectValidationError(f"Note {key}: {error}", stage="note", note=key) from error
        if project_plan and values["space_id"] != source_space:
            details["source_space_id"] = source_space
            details["source_transfers"] = [claim["transfer_reason"] for claim in values["claims"]]
        target_id = details["document_id"]
        if target_id in id_by_key.values():
            raise ValueError("Combine edits to the same note into one change.")
        id_by_key[key] = target_id
        children.append(
            {
                "key": key,
                "depends_on": list(dict.fromkeys(dependencies)),
                "mode": mode,
                "packet": packet,
                "path": location,
                "details": details,
            }
        )
    if project_plan:
        overview = next(
            (child for child in children if child["key"] == core_roles.get("overview")), None
        )
        if overview and "idea" in core_roles and core_roles["idea"] not in overview["depends_on"]:
            raise ValueError(
                "Stage Project idea first and link to it from Overview using change:IDEA_KEY."
            )
        if project_plan["previous_status"] is None and (not overview or "idea" not in core_roles):
            raise ValueError(
                "New projects need a structured Project idea and an Overview linked to it. Stage idea first and link using change:IDEA_KEY."
            )
    if sum(len(child["details"]["diff"].encode()) for child in children) > 360_000:
        raise ValueError(
            "The batch diff is too large for one review. Use smaller groups of changes."
        )
    body = {
        "title": spec["title"],
        "space": project_plan["id"] if project_plan else source_space,
        "changes": children,
    }
    if project_plan:
        body["project"] = project_plan
    proposal = digest(["batch", body, path]) if project_plan else digest(["batch", children, path])
    while db.execute(
        "SELECT 1 FROM mcp_previews WHERE id=? AND state='cancelled'", (proposal,)
    ).fetchone():
        proposal = digest([proposal, "new preview"])
    db.execute(
        "INSERT OR IGNORE INTO mcp_previews VALUES(?,?,?,?,?,NULL)",
        (proposal, "batch", json.dumps(body), json.dumps(path), "pending"),
    )
    row = db.execute("SELECT * FROM mcp_previews WHERE id=?", (proposal,)).fetchone()
    return batch_detail(row)


def batch_detail(row):
    summary = proposal_summary(row)
    packet = json.loads(row["packet"])
    if "project" in packet:
        summary["project"] = packet["project"]
    children = packet["changes"]
    progress = summary.pop("receipt") or {}
    results = progress.get("results", {})
    return {
        **summary,
        "approved_keys": progress.get("approved_keys"),
        **({"retry": progress["retry"]} if progress.get("retry") else {}),
        "changes": [
            {
                **child["details"],
                "key": child["key"],
                "depends_on": child["depends_on"],
                **results.get(child["key"], {"state": "pending"}),
            }
            for child in children
        ],
    }


def apply_batch(db, editor, row, keys):
    if row["state"] == "cancelled":
        return batch_detail(row)
    body = json.loads(row["packet"])
    children = body["changes"]
    known = {child["key"] for child in children}
    if (
        not isinstance(keys, list)
        or not keys
        or not all(isinstance(key, str) for key in keys)
        or len(set(keys)) != len(keys)
        or not set(keys) <= known
    ):
        raise ValueError("Approve the exact nonempty set of reviewed change keys.")
    selected = set(keys)
    progress = json.loads(row["result"]) if row["result"] else None
    if progress and selected != set(progress["approved_keys"]):
        raise ValueError("The approved selection is fixed once application begins.")
    if row["state"] == "committed":
        return batch_detail(row)
    if not progress:
        if body.get("project", {}).get("previous_status", "existing") is None:
            core = {
                child["key"]
                for child in children
                if child["packet"].get("document_role") in ("idea", "overview")
            }
            if core - selected:
                raise ValueError(
                    "Approve both the Project idea and Overview to create the project."
                )
        for child in children:
            if child["key"] in selected and set(child["depends_on"]) - selected:
                raise ValueError("Approve the linked dependencies or omit their dependent changes.")
            if child["key"] in selected:
                require_project_destination(child["packet"]["space"], child["mode"])
        progress = {
            "approved_keys": sorted(selected),
            "results": {key: {"state": "omitted"} for key in sorted(known - selected)},
        }
        save_batch_progress(db, row["id"], "applying", progress)
    results = progress["results"]
    progress.pop("retry", None)
    if body.get("project") and not progress.get("project_applied"):
        try:
            with editor.rebuild_lock(), editor.owner_mutation_lock():
                editor.workspaces.apply_project(body["project"])
        except WikiBusy:
            return waiting_for_batch(db, row["id"], progress, "wiki_refreshing")
        except Invalid as error:
            results.update({key: {"state": "failed", "error": str(error)} for key in selected})
            save_batch_progress(db, row["id"], "partial", progress)
            return batch_detail(
                db.execute("SELECT * FROM mcp_previews WHERE id=?", (row["id"],)).fetchone()
            )
        progress["project_applied"] = True
        save_batch_progress(db, row["id"], "applying", progress)
    for child in children:
        key = child["key"]
        if key in results:
            continue
        if any(results.get(dep, {}).get("state") == "failed" for dep in child["depends_on"]):
            results[key] = {"state": "failed", "error": "A linked dependency could not be saved."}
            save_batch_progress(db, row["id"], "applying", progress)
            continue
        if any(results.get(dep, {}).get("state") != "saved" for dep in child["depends_on"]):
            continue
        packet, path = child["packet"], child["path"]
        try:
            if child["mode"] == "checkpoint":
                receipt = checkpoint(db, packet, editor, digest(packet), path)
            else:
                receipt = publish(db, packet, editor, True, path)
        except WikiBusy:
            db.rollback()
            return waiting_for_batch(db, row["id"], progress, "wiki_refreshing")
        except OSError as error:
            db.rollback()
            logging.warning("Batch operation needs retry: %s", type(error).__name__)
            return waiting_for_batch(db, row["id"], progress, "storage_unavailable")
        except (Conflict, Invalid, ProtectedNote, ValueError) as error:
            db.rollback()
            results[key] = {
                "state": "failed",
                "error": str(error),
                "diagnostic": project_error(error, stage="apply", note=key),
            }
        else:
            results[key] = {"state": "saved", "receipt": receipt}
        save_batch_progress(db, row["id"], "applying", progress)
    if len(results) == len(children):
        state = (
            "committed"
            if all(item["state"] != "failed" for item in results.values())
            else "partial"
        )
        save_batch_progress(db, row["id"], state, progress)
    return batch_detail(
        db.execute("SELECT * FROM mcp_previews WHERE id=?", (row["id"],)).fetchone()
    )


def save_batch_progress(db, proposal, state, progress):
    db.execute(
        "UPDATE mcp_previews SET state=?,result=? WHERE id=?",
        (state, json.dumps(progress), proposal),
    )
    db.commit()


def waiting_for_batch(db, proposal, progress, reason):
    guidance = {
        "wiki_refreshing": "The Wiki is refreshing. Retry after the refresh with the same proposal ID and approved keys.",
        "storage_unavailable": "The write could not complete. Check status and retry with the same proposal ID and approved keys.",
    }
    progress["retry"] = {"reason": reason, "message": guidance[reason]}
    save_batch_progress(db, proposal, "applying", progress)
    return batch_detail(db.execute("SELECT * FROM mcp_previews WHERE id=?", (proposal,)).fetchone())


def open_work(editor, space="", after="", limit=20):
    if type(limit) is not int or not 1 <= limit <= 50 or not isinstance(after, str):
        raise ValueError("Choose a page size from 1 to 50.")
    if space:
        checked_path(editor, space)
    tree = editor.workspaces.catalog()
    results = []
    for item in sorted(editor.listing()["notes"], key=lambda entry: entry["id"]):
        where = item["workspace"]
        snapshot = item.get("checkpoint")
        ident = item["id"]
        if (
            ident <= after
            or not snapshot
            or snapshot["status"] not in ("ongoing", "reopened")
            or (space and space not in ancestor_ids(where, tree))
        ):
            continue
        text = editor.notes.get(ident[6:])["markdown"]
        sources = editor.get(ident)["conversation_sources"]
        actions = []
        for line in text.splitlines():
            for label in ("Next action", "Open question"):
                prefix = f"- **{label}** — "
                if line.startswith(prefix):
                    actions.append({"kind": label, "text": line.removeprefix(prefix)})
        results.append(
            {
                "document_id": "owner/" + ident[6:],
                "title": item["title"],
                "space_id": where,
                "breadcrumb": breadcrumb(where, tree),
                "status": snapshot["status"],
                "open_work": actions,
                "sources": sources,
            }
        )
        if len(results) > limit:
            break
    return {
        "results": results[:limit],
        "next_after": results[limit - 1]["document_id"].replace("owner/", "owner:", 1)
        if len(results) > limit
        else None,
    }


def proposal_summary(row):
    packet = json.loads(row["packet"])
    path = json.loads(row["path"])
    return {
        "proposal_id": row["id"],
        "state": row["state"],
        "mode": row["mode"],
        "title": packet["title"],
        "space_id": packet["space"],
        "breadcrumb": path[1],
        "receipt": json.loads(row["result"]) if row["result"] else None,
    }


def proposal_history(db, state="", before=None, limit=20):
    if (
        state not in ("", "pending", "applying", "partial", "committed", "cancelled")
        or type(limit) is not int
        or not 1 <= limit <= 50
    ):
        raise ValueError("Invalid proposal listing filters.")
    if before is not None and (type(before) is not int or before < 1):
        raise ValueError("Invalid proposal cursor.")
    rows = db.execute(
        """SELECT rowid,* FROM mcp_previews WHERE (?='' OR state=?) AND (? IS NULL OR rowid<?)
           ORDER BY rowid DESC LIMIT ?""",
        (state, state, before, before, limit + 1),
    ).fetchall()
    return {
        "results": [proposal_summary(row) for row in rows[:limit]],
        "next_before": rows[limit - 1]["rowid"] if len(rows) > limit else None,
    }


def published_status(editor, receipt):
    ident = receipt.get("id", "")
    revision = receipt.get("published_revision")
    if ident.startswith("owner/") and revision:
        try:
            status = editor.publication("owner:" + ident[6:])
        except (Invalid, OSError):
            return "unavailable"
        if status["published_revision"] == revision:
            return "published"
        if status["saved_revision"] == revision:
            return "awaiting publication"
        return "superseded"
    return "check published reader"


def proposal_detail(db, editor, row):
    if row["mode"] == "batch":
        detail = batch_detail(row)
        for change in detail["changes"]:
            if change.get("receipt"):
                change["publication_status"] = published_status(editor, change["receipt"])
        return detail
    summary = proposal_summary(row)
    if summary.get("receipt"):
        summary["publication_status"] = published_status(editor, summary["receipt"])
    stored = db.execute("SELECT body FROM mcp_preview_details WHERE id=?", (row["id"],)).fetchone()
    if stored:
        return {**json.loads(stored["body"]), **summary}
    packet = json.loads(row["packet"])
    summary.update(
        base_revision=packet.get("target_revision", packet.get("base_revision")),
        document_id=packet.get("target"),
        claims=[
            {k: c[k] for k in ("status", "statement", "version", "turn")} for c in packet["claims"]
        ],
    )
    if row["mode"] == "checkpoint":
        from continuity import source

        summary["document_id"] = checkpoint_id(
            source(db, packet["version"])["source_key"], packet.get("checkpoint_target")
        )
    if row["state"] == "pending":
        try:
            if row["mode"] in ("append", "create"):
                review = publish(db, packet, editor)["review"]
            else:
                review = checkpoint(db, packet, editor)["review"]
            summary["review"] = review
        except (ValueError, ProtectedNote, WikiBusy, Invalid, Conflict) as error:
            summary["review_error"] = str(error)
    return summary


def direct_project_ingestion(db, editor, args, *, resume=False):
    if resume:
        if set(args) != {"ingestion_id"}:
            raise ValueError("Resume the saved Project ingestion by ID.")
        ident = args["ingestion_id"]
    else:
        if (
            set(args) != {"project", "title", "provider", "session_id", "turns", "changes"}
            or not isinstance(args["project"], dict)
            or not args["project"]
        ):
            raise ValueError(
                "Supply a dedicated project, source and changes. Direct ingestion is exclusive to Horizon / Projects."
            )
        spec = {**args, "space_id": PROJECTS, "coverage": "partial context"}
        ident = digest(["direct-project-ingestion-v1", spec])
        db.execute(
            "INSERT OR IGNORE INTO direct_project_ingestions VALUES(?,?,NULL)",
            (ident, json.dumps(spec)),
        )
        db.commit()
    item = db.execute("SELECT * FROM direct_project_ingestions WHERE id=?", (ident,)).fetchone()
    if not item:
        raise ValueError("Unknown Project ingestion.")
    failure = db.execute(
        "SELECT error FROM project_ingestion_failures WHERE id=?", (ident,)
    ).fetchone()
    if failure:
        try:
            recorded = json.loads(failure["error"])
        except (ValueError, TypeError):
            recorded = {
                "error": failure["error"],
                "diagnostic": project_error(ValueError(), stage="validation"),
            }
        return {"ingestion_id": ident, "state": "rejected", **recorded}
    proposal = item["proposal"]
    saved = (
        db.execute("SELECT * FROM mcp_previews WHERE id=?", (proposal,)).fetchone()
        if proposal
        else None
    )
    if saved is not None and saved["state"] in ("committed", "partial", "cancelled"):
        result = batch_detail(saved)
    else:
        try:
            with editor.rebuild_lock():
                if not proposal:
                    with editor.owner_mutation_lock():
                        staged = preview_batch(db, editor, json.loads(item["spec"]), direct=True)
                    proposal = staged["proposal_id"]
                    db.execute(
                        "UPDATE direct_project_ingestions SET proposal=? WHERE id=?",
                        (proposal, ident),
                    )
                    db.commit()
                    saved = db.execute(
                        "SELECT * FROM mcp_previews WHERE id=?", (proposal,)
                    ).fetchone()
                keys = [child["key"] for child in json.loads(saved["packet"])["changes"]]
                result = apply_batch(db, editor, saved, keys)
        except WikiBusy:
            return queue_project_retry(db, ident, "wiki_refreshing")
    if result.get("retry"):
        result["retry"] = queue_project_retry(db, ident, result["retry"]["reason"])["retry"]
    else:
        db.execute("DELETE FROM project_ingestion_retry WHERE id=?", (ident,))
    return {
        "ingestion_id": ident,
        "state": result["state"],
        "project": result.get("project"),
        **({"retry": result["retry"]} if result.get("retry") else {}),
        "changes": [
            {
                k: child[k]
                for k in (
                    "key",
                    "title",
                    "target_title",
                    "document_id",
                    "breadcrumb",
                    "space_id",
                    "section_coverage",
                    "state",
                    "error",
                    "diagnostic",
                    "receipt",
                )
                if k in child
            }
            for child in result["changes"]
        ],
    }


def queue_project_retry(db, ident, reason):
    db.execute(
        "INSERT OR IGNORE INTO project_ingestion_retry VALUES(?,?,0)", (ident, time.time() + 20)
    )
    return {
        "ingestion_id": ident,
        "state": "applying",
        "retry": {
            "reason": reason,
            "automatic": True,
            "message": "Wiki will retry automatically. Check the same ingestion ID for its receipt.",
        },
    }


def drain_project_ingestions(db, editor):
    rows = db.execute(
        "SELECT id,attempts FROM project_ingestion_retry WHERE next_at<=? "
        "ORDER BY next_at,id LIMIT 8",
        (time.time(),),
    ).fetchall()
    if not rows:
        return {"state": "idle"}
    results = []
    try:
        with editor.rebuild_lock():
            until = time.monotonic() + 5
            for ident, attempts in rows:
                results.append(retry_project_ingestion(db, editor, ident, attempts))
                db.commit()
                if time.monotonic() >= until:
                    break
    except WikiBusy:
        # Publication contention is expected and needs no storage-error backoff.
        return {"state": "waiting_for_publication"}
    return {"state": "drained", "results": results}


def retry_project_ingestion(db, editor, ident, attempts):
    try:
        result = direct_project_ingestion(db, editor, {"ingestion_id": ident}, resume=True)
    except (ValueError, Invalid, ProtectedNote, Conflict, KeyError, TypeError) as error:
        db.rollback()
        message = (
            str(error)
            if not isinstance(error, (KeyError, TypeError))
            else "Invalid Project ingestion fields."
        )
        diagnostic = project_error(error, stage="validation")
        db.execute(
            "INSERT OR REPLACE INTO project_ingestion_failures VALUES(?,?)",
            (ident, json.dumps({"error": message[:400], "diagnostic": diagnostic})),
        )
        result = {"state": "rejected"}
    except (WikiBusy, OSError, sqlite3.OperationalError):
        db.rollback()
        result = {"state": "applying"}
    if result["state"] == "applying":
        delay = min(120, 20 * (attempts + 1))
        db.execute(
            "UPDATE project_ingestion_retry SET next_at=?,attempts=? WHERE id=?",
            (time.time() + delay, attempts + 1, ident),
        )
    else:
        db.execute("DELETE FROM project_ingestion_retry WHERE id=?", (ident,))
    return {"ingestion_id": ident, "state": result["state"]}


def dispatch(editor, dbfile, op, args):
    if op == "writing_guidance":
        space = args["space_id"]
        ancestors, label = checked_path(editor, space)
        selected = writing_profile(ancestors)
        workflow = {
            "projects": "ingest_wiki_project",
            "todo": "add_wiki_todo",
            "standards": None,
        }.get(selected, "preview_wiki_update")
        return {
            "space_id": space,
            "breadcrumb": label,
            "write_tool": workflow,
            "policy_scope": selected,
            "shared_standard": STANDARDS["wiki-writing"],
            "destination_standard": STANDARDS.get(selected) if selected != "wiki-writing" else None,
            "direct_save": selected in ("todo", "projects"),
        }
    if op == "prepare_file_upload":
        return prepare_upload(editor, **args)
    if op == "file_upload_status":
        return upload_status(editor, **args)
    if op == "add_todo":
        return create_todo(editor, **args)
    if op == "list_todos":
        if args:
            raise ValueError("List canonical To Do notes without arguments.")
        return list_todos(editor)
    if op == "projects":
        from space_tree import PROJECT_STATES

        if args.get("status") and args["status"] not in PROJECT_STATES:
            raise ValueError("Choose idea, ongoing or maintaining.")
        return {
            "projects": [
                {"id": s["id"], "name": s["name"], "path": s["path"], "status": s["project_status"]}
                for s in editor.workspaces.public()
                if s["project_status"]
                and (not args.get("status") or args["status"] == s["project_status"])
            ]
        }
    if op == "project_documents":
        state = editor.workspaces.read()
        ident = args["space_id"]
        path = checked_path(editor, ident)
        if ident not in editor.workspaces.catalog(state)["effective_project_statuses"]:
            raise ValueError("Choose a dedicated project ID.")
        return {
            "space_id": ident,
            "breadcrumb": path[1],
            "roles": {
                role: sorted(project_role_notes(editor, ident, role, state))
                for role in ("idea", "overview")
            },
        }
    if op == "project_status":
        with editor.owner_mutation_lock():
            return editor.workspaces.set_project_status(
                args["space_id"], args["status"], args["expected_status"]
            )
    if op == "rename_project":
        expected = args["expected_name"]
        if not isinstance(expected, str) or not expected.strip():
            raise ValueError("Supply the current project name for review.")
        with editor.owner_mutation_lock():
            return editor.workspaces.rename(
                args["space_id"], args["name"], expected_project_name=expected
            )
    if op == "create_project":
        with editor.owner_mutation_lock():
            return editor.workspaces.create(args["name"], "horizon/projects/idea")
    if op == "open_work":
        return open_work(editor, **args)
    if op == "resolve":
        return candidates(editor, **args)
    with database(dbfile) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS mcp_previews(id TEXT PRIMARY KEY,mode TEXT,packet TEXT,path TEXT,state TEXT,result TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS mcp_preview_details(id TEXT PRIMARY KEY,body TEXT NOT NULL)"
        )
        if op in ("ingest_project", "resume_project_ingestion", "drain_project_ingestions"):
            db.execute(
                "CREATE TABLE IF NOT EXISTS direct_project_ingestions(id TEXT PRIMARY KEY,spec TEXT NOT NULL,proposal TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS project_ingestion_retry(id TEXT PRIMARY KEY,next_at REAL NOT NULL,attempts INTEGER NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS project_ingestion_failures(id TEXT PRIMARY KEY,error TEXT NOT NULL)"
            )
            if op == "drain_project_ingestions":
                if args:
                    raise ValueError("The retry worker takes no arguments.")
                return drain_project_ingestions(db, editor)
            return direct_project_ingestion(
                db, editor, args, resume=op == "resume_project_ingestion"
            )
        if op == "history":
            return proposal_history(db, **args)
        if op == "preview":
            return preview(db, editor, args)
        if op == "preview_batch":
            if args.get("project") is not None:
                with editor.rebuild_lock():
                    return preview_batch(db, editor, args)
            return preview_batch(db, editor, args)
        row = db.execute("SELECT * FROM mcp_previews WHERE id=?", (args["proposal_id"],)).fetchone()
        if not row:
            raise ValueError("Unknown proposal.")
        if op == "detail":
            return proposal_detail(db, editor, row)
        if op not in ("commit", "status", "cancel"):
            raise ValueError("Unknown operation.")
        if row["mode"] == "batch":
            if op == "commit":
                return apply_batch(db, editor, row, args.get("approved_keys"))
            if op == "cancel":
                if row["state"] == "pending":
                    db.execute("UPDATE mcp_previews SET state='cancelled' WHERE id=?", (row["id"],))
                    row = db.execute(
                        "SELECT * FROM mcp_previews WHERE id=?", (row["id"],)
                    ).fetchone()
                elif row["state"] == "applying":
                    raise ValueError(
                        "Application has begun. Resume it with the original approved selection."
                    )
            return batch_detail(row)
        if args.get("approved_keys") is not None:
            raise ValueError("This proposal contains one update.")
        if row["state"] == "pending" and op == "commit":
            packet = json.loads(row["packet"])
            require_project_destination(packet["space"], row["mode"])
            path = json.loads(row["path"])
            if row["mode"] in ("append", "create"):
                result = publish(db, packet, editor, True, path)
            else:
                result = checkpoint(db, packet, editor, digest(packet), path)
            db.execute(
                "UPDATE mcp_previews SET state='committed',result=? WHERE id=?",
                (json.dumps(result), row["id"]),
            )
        elif row["state"] == "pending" and op == "cancel":
            db.execute("UPDATE mcp_previews SET state='cancelled' WHERE id=?", (row["id"],))
        state, result = db.execute(
            "SELECT state,result FROM mcp_previews WHERE id=?", (row["id"],)
        ).fetchone()
        return {
            "proposal_id": row["id"],
            "state": state,
            "receipt": json.loads(result) if result else None,
        }


def serve(root):
    editor = Editor(root, "local-owner")
    with socket.socket(socket.AF_UNIX) as listener:
        path = root / "runtime/write.sock"
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        path.chmod(0o600)
        listener.listen(16)
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(20)
                operation = None
                try:
                    with conn.makefile("rb") as stream:
                        raw = stream.readline(MAX_REQUEST + 1)
                        if len(raw) > MAX_REQUEST or not raw.endswith(b"\n"):
                            raise ValueError("Request too large.")
                        req = json.loads(raw)
                        operation = req["operation"]
                        if operation == "receive_file_upload":
                            receive_upload(editor, conn, stream, req["arguments"])
                            continue
                    result = dispatch(
                        editor,
                        root / "runtime/continuity-private/evidence.sqlite",
                        operation,
                        req["arguments"],
                    )
                except WikiBusy:
                    result = {
                        "error": "The Wiki is refreshing. Retry after publication completes.",
                        "diagnostic": {
                            "code": "wiki_refreshing",
                            "stage": "publication",
                            "retryable": True,
                            "next_action": "retry_after_refresh",
                        },
                    }
                except (ValueError, ProtectedNote, Invalid, Conflict) as err:
                    result = {"error": str(err)[:400], "diagnostic": project_error(err)}
                except (KeyError, TypeError):
                    result = {
                        "error": "A request field is missing or has the wrong type. Check the tool schema.",
                        "diagnostic": {
                            "code": "invalid_request",
                            "stage": "request",
                            "retryable": False,
                            "next_action": "correct_and_resubmit",
                        },
                    }
                except (OSError, sqlite3.OperationalError) as err:
                    logging.warning("Writer temporarily unavailable: %s", type(err).__name__)
                    result = {
                        "error": "The Wiki writer or storage is temporarily unavailable. Check the receipt before retrying.",
                        "diagnostic": {
                            "code": "storage_unavailable",
                            "stage": "write",
                            "retryable": True,
                            "next_action": "check_receipt_then_retry",
                        },
                    }
                except Exception as err:
                    incident = secrets.token_hex(6)
                    logging.error(
                        "Writer incident %s operation=%s exception=%s",
                        incident,
                        operation,
                        type(err).__name__,
                    )
                    result = {
                        "error": f"An unexpected Wiki error occurred. Incident {incident}. Check the receipt before retrying.",
                        "diagnostic": {
                            "code": "internal_error",
                            "incident_id": incident,
                            "stage": "write",
                            "retryable": False,
                            "next_action": "check_receipt_and_report_incident",
                        },
                    }
                try:
                    conn.sendall(json.dumps(result).encode() + b"\n")
                except OSError:
                    pass


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
