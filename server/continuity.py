"""Review evidence and publish portable, attributed knowledge through Mnemos owner storage."""

import settings

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from contextlib import closing, contextmanager
from urllib.parse import parse_qs, urlencode, urlsplit
import shutil
import tempfile
from note_identity import (
    editable_shared,
    CATEGORIES,
    category_for,
    citation_fingerprints,
    contribution_directory,
    conversation_sources,
    receipt_path,
)
from proposals import suggestions
from owner_store import Invalid
from intake import archive_evidence, database, digest, import_file, store, turns
from markdown_it import MarkdownIt

from project_doc_standard import (
    EVIDENCE_SECTIONS,
    EVIDENCE_STATUSES,
    FLOW_DIAGRAM,
    MAINTAINER_REVIEW,
    PROJECT_MAX_CLAIMS,
    REQUIRED_TABLES,
    STANDARD,
)
from project_source import review_source, source_markdown
from wiki_standards import writing_profile

DAILY_SPACE = "work/activity/daily"
DAILY_PROFILE = "daily_activity"
PROJECT_PROFILE = "project_documentation"
MARKDOWN_PROFILE = "knowledge_markdown"
PROJECT_DOC_SECTIONS = {
    "idea": "documents",
    "overview": "overview",
    "blueprint": "blueprints",
    "runbook": "documents",
    "document": "documents",
    "research": "research",
    "question": "questions",
    "decision": "choices",
}
WIKI_LINK = re.compile(r"\[\[([^\[\]\r\n|]+)(?:\|([^\[\]\r\n]+))?\]\]")

STATUSES = frozenset(EVIDENCE_STATUSES)
RELATIONS = {"supports", "depends on", "contradicts", "supersedes", "related to"}


def check_claim_shape(claim, *, structured, stored=False):
    required = {"status", "statement", "turn", "quote"}
    if stored:
        required.add("version")
    allowed = required | {"transfer_reason", "conversation_title", "include_quote"}
    if structured:
        allowed |= {"source_file", "source_locator"}
    if not isinstance(claim, dict):
        raise ValueError("claim must be an object")
    missing = sorted(required - claim.keys())
    unknown = sorted(claim.keys() - allowed)
    if missing or unknown:
        messages = []
        if missing:
            messages.append("missing " + ", ".join(missing))
        if unknown:
            # Mention the common aliases without echoing arbitrary input.
            aliases = [key for key in ("line", "turn_id", "version") if key in unknown]
            messages.append(
                "unexpected " + ", ".join(aliases)
                if len(aliases) == len(unknown)
                else f"{len(unknown)} unsupported field(s)"
            )
        raise ValueError("; ".join(messages) + ". Use turn, quote, statement and status.")
    if not isinstance(claim["status"], str) or claim["status"] not in STATUSES:
        raise ValueError("status must be one of: " + ", ".join(EVIDENCE_STATUSES) + ".")
    for key in ("turn", "quote", "statement"):
        if not isinstance(claim[key], str) or not claim[key].strip():
            raise ValueError(f"{key} must be a nonempty string.")


def source(db, ident):
    row = db.execute("SELECT * FROM versions WHERE id=?", (ident,)).fetchone()
    if row is None:
        raise ValueError("Unknown source version")
    return row


def line(value, maximum):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > maximum
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("A nonempty single line is required")
    if "[[" in value or "]]" in value or "](" in value or "<" in value:
        raise ValueError("Add connections using the reviewed links field")
    return value.strip()


def project_markdown(body, title):
    document, prose = knowledge_markdown(body, title, appending=False)
    if len(re.findall(r"^## [^\n]+", prose, re.M)) < 2:
        raise ValueError("Use at least two meaningful section headings in project documentation.")
    return document


MERMAID_FLOW_HEADER = re.compile(r"^(?:flowchart|graph)\s+(?:TB|TD|BT|RL|LR)\b", re.I)
MERMAID_OTHER_HEADER = re.compile(
    r"^(?:sequenceDiagram|stateDiagram(?:-v2)?|erDiagram|classDiagram)\b"
)
MERMAID_UNSUPPORTED = re.compile(
    r"%%\{|^\s*---\s*$|(?:^|;)\s*(?:click|style|classDef|linkStyle)\b"
    r"|\b(?:url|href)\s*[:(]|@\{[^}]*\b(?:img|icon)\s*:",
    re.I | re.M,
)


def mermaid_source_lines(source):
    return [
        line.strip()
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("%%")
    ]


def validate_mermaid_blocks(markdown):
    if "mermaid" not in markdown.casefold():
        return
    for token in MarkdownIt("commonmark").parse(markdown):
        if token.type != "fence" or token.info.strip().casefold() != "mermaid":
            continue
        lines = mermaid_source_lines(token.content)
        if (
            not lines
            or len(token.content) > 6000
            or MERMAID_UNSUPPORTED.search(token.content)
            or not (MERMAID_FLOW_HEADER.match(lines[0]) or MERMAID_OTHER_HEADER.match(lines[0]))
        ):
            raise ValueError(
                "Use a supported Mermaid diagram type such as flowchart TD or sequenceDiagram, "
                "without directives, links or custom styling."
            )


def knowledge_markdown(body, title, *, appending):
    if (
        not isinstance(body, str)
        or not body.strip()
        or len(body.encode()) > 48_000
        or any(ord(c) < 32 and c not in "\n\t" for c in body)
    ):
        raise ValueError("Supply nonempty Markdown up to 48 KB.")
    rows = body.rstrip().splitlines()
    if not appending and rows[0] != "# " + title:
        raise ValueError("Start a new note with a heading matching its title.")
    prose = []
    fence = None
    for row in rows:
        opening = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", row)
        if fence:
            if (
                opening
                and opening[1][0] == fence[0]
                and len(opening[1]) >= len(fence)
                and not opening[2].strip()
            ):
                fence = None
            continue
        if opening:
            fence = opening[1]
            continue
        if appending and re.match(r"^ {0,3}#(?:\s|$)", row):
            raise ValueError("Append only the new text. Use second-level or deeper headings.")
        prose.append(re.sub(r"(`+)(.*?)\1", "", row))
    if fence:
        raise ValueError("Close the fenced code block before submitting.")
    visible = "\n".join(prose)
    if re.search(r"<\s*(?:[!?/]|[a-z][a-z0-9-]*(?:\s|/?>))", visible, re.I):
        raise ValueError("Use Markdown without embedded HTML.")
    validate_mermaid_blocks(body)
    return body.rstrip() + "\n", visible


def duplicate_knowledge_title(editor, title, space, state, create_id):
    from space_tree import catalog, location, note_in_trash

    tree = catalog(state)
    key = title.strip().casefold()
    for path in (editor.vault / "owner").glob("*.md"):
        web = "owner:" + path.stem
        if (
            path.stem == create_id
            or not re.fullmatch(r"[a-f0-9]{32}", path.stem)
            or note_in_trash(web, tree)
            or location(web, tree) != space
        ):
            continue
        heading = next(
            (
                row[2:]
                for row in editor.notes.get(path.stem)["markdown"].splitlines()
                if row.startswith("# ")
            ),
            "",
        )
        if heading.strip().casefold() == key:
            return "owner/" + path.stem
    if (editor.root / "site-data/wiki-search.sqlite").is_file():
        with closing(editor._db()) as db:
            for row in db.execute(
                "SELECT id,title FROM notes WHERE title=? COLLATE NOCASE AND id NOT LIKE 'owner/%'",
                (title,),
            ):
                web = "generated:" + row["id"]
                if not note_in_trash(web, tree) and location(web, tree) == space:
                    return row["id"]
    return None


def complete_table_rows(tokens, columns):
    headings = [column.casefold() for column in columns]
    best = 0
    header = []
    row = []
    in_header = False
    rows = 0
    for token in tokens:
        if token.type == "table_open":
            header = []
            rows = 0
        elif token.type == "thead_open":
            in_header = True
        elif token.type == "thead_close":
            in_header = False
        elif token.type == "tr_open":
            row = []
        elif token.type == "inline":
            row.append(token.content.strip())
        elif token.type == "tr_close":
            if in_header:
                header = [cell.casefold() for cell in row]
            elif len(row) == len(headings) and all(
                cell and cell.casefold() not in {"—", "-", "tbd", "n/a", "todo"} for cell in row
            ):
                rows += 1
        elif token.type == "table_close" and header == headings:
            best = max(best, rows)
    return best


def check_handoff_format(role, sections, coverage):
    parser = MarkdownIt("commonmark").enable("table")
    required = REQUIRED_TABLES.get(role, {})
    mapped = set(required)
    if role == FLOW_DIAGRAM["role"]:
        mapped.update(FLOW_DIAGRAM["sections"])
    parsed = {key: parser.parse("\n".join(sections[key])) for key in mapped}
    for key, columns in required.items():
        count = complete_table_rows(parsed[key], columns)
        if not count:
            names = " | ".join(columns)
            raise ValueError(
                f"{coverage[key]['heading']} needs a Markdown table with these columns and at least one complete row: {names}."
            )
        coverage[key]["required_table_rows"] = count
    if role != FLOW_DIAGRAM["role"]:
        return
    arrows = re.compile(r"(?:--?>|[→⇒↳↓]|[├└]──)")
    for key in FLOW_DIAGRAM["sections"]:
        for token in parsed[key]:
            if (
                token.type != "fence"
                or token.info.strip().casefold() not in FLOW_DIAGRAM["formats"]
            ):
                continue
            lines = mermaid_source_lines(token.content)
            if not lines or not MERMAID_FLOW_HEADER.match(lines[0]):
                continue
            labels = [
                part
                for part in arrows.split("\n".join(lines[1:]))
                if any(char.isalpha() for char in part)
            ]
            if len(labels) >= 2 and len(set(part.strip() for part in labels)) >= 2:
                coverage[key]["flow_diagram"] = "present"
                return
    if any(
        re.match(r"(?i)^flow diagram\s*[—–:-]\s*\S", gap)
        for gap in coverage["runtime"]["evidence_gaps"]
    ):
        coverage["runtime"]["flow_diagram"] = "evidence gap"
        return
    raise ValueError(
        "Design or Runtime needs a fenced Mermaid flowchart with named steps and arrows. If unavailable, add a specific 'Evidence gap: Flow diagram — …' line to Runtime."
    )


def project_section_coverage(
    body, role, section_map, claims, *, source_kind=None, maintainer_review=None
):
    required = STANDARD.get(role, {})
    if not required:
        return {}
    if not isinstance(section_map, dict) or set(section_map) != set(required):
        raise ValueError(f"Supply section_map for {role} with these keys: {', '.join(required)}.")
    if not all(isinstance(x, str) and x.strip() for x in section_map.values()):
        raise ValueError("Section map values must be Markdown heading titles.")
    if len(set(section_map.values())) != len(section_map):
        raise ValueError("Map each required section to a different heading.")
    headings = {}
    current = []
    fence = None
    mapped_names = set(section_map.values())

    def record_line(line):
        # An unmapped subheading belongs to its parent section. A section
        # with its own required heading must carry its own evidence.
        for _, name, section in reversed(current):
            section.append(line)
            if name in mapped_names:
                break

    for line in body.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            record_line(line)
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
            continue
        if marker:
            fence = marker[1]
            record_line(line)
            continue
        heading = re.match(r"^(#{2,6}) (.+?)\s*#*$", line)
        if heading:
            level = len(heading[1])
            while current and current[-1][0] >= level:
                current.pop()
            section = []
            name = heading[2].rstrip()
            current.append((level, name, section))
            headings.setdefault(name, []).append(section)
        else:
            record_line(line)
    checks = MAINTAINER_REVIEW.get(role, {})
    if maintainer_review is not None:
        if (
            not isinstance(maintainer_review, dict)
            or set(maintainer_review) != set(checks)
            or not all(
                isinstance(line, str) and line.strip() for line in maintainer_review.values()
            )
            or len(set(maintainer_review.values())) != len(checks)
        ):
            raise ValueError(
                f"Supply a distinct exact draft line for each maintainer_review key: {', '.join(checks)}."
            )
    coverage = {}
    for key, title in section_map.items():
        sections = headings.get(title, [])
        if len(sections) != 1 or not any(line.strip() for line in sections[0]):
            raise ValueError(f"Write a nonempty, uniquely named Markdown section for {key}.")
        lines = sections[0]
        references = [claim for claim in claims if claim.get("statement") in lines]
        gaps = [
            gap
            for row in lines
            if (gap := re.fullmatch(r"(?:- )?(?:\*\*)?Evidence gap:(?:\*\*)?\s+(.+)", row.strip()))
        ]
        if key in EVIDENCE_SECTIONS.get(role, ()) and not references and not gaps:
            raise ValueError(
                f"Cite evidence in {title}, or state the specific missing evidence in an Evidence gap: line."
            )
        file_locations = sorted(
            {
                (c["source_file"], c["source_locator"])
                for c in references
                if isinstance(c.get("source_file"), str)
                and c["source_file"].strip()
                and isinstance(c.get("source_locator"), str)
                and c["source_locator"].strip()
            }
        )
        if (
            source_kind == "repository"
            and key in EVIDENCE_SECTIONS.get(role, ())
            and not file_locations
            and not gaps
        ):
            raise ValueError(
                f"Cite a source file and locator in {title}, or state the specific missing evidence in an Evidence gap: line."
            )
        coverage[key] = {
            "heading": title,
            "citations": len(references),
            "source_files": sorted({c["source_file"] for c in references if c.get("source_file")}),
            "source_locations": [
                {"file": file, "locator": locator} for file, locator in file_locations
            ],
            "evidence_gaps": [gap[1] for gap in gaps],
        }
        if maintainer_review is not None and key in checks:
            anchor = maintainer_review[key]
            if anchor not in lines:
                raise ValueError(f"maintainer_review.{key} must be an exact line in {title}.")
            if any(anchor.strip() == match[0] for match in gaps):
                coverage[key]["maintainer_review"] = "evidence gap"
            elif any(
                c["statement"] == anchor
                and str(c.get("source_file", "")).strip()
                and str(c.get("source_locator", "")).strip()
                for c in references
            ):
                coverage[key]["maintainer_review"] = "source cited"
            else:
                raise ValueError(
                    f"maintainer_review.{key} needs a matching claim with source_file and source_locator, or a specific Evidence gap line."
                )
    if maintainer_review is not None:
        mapped_sections = {key: headings[heading][0] for key, heading in section_map.items()}
        check_handoff_format(role, mapped_sections, coverage)
    return coverage


def project_role_notes(editor, project_id, role, organization):
    """Resolve the saved role and recognize canonical titles from older publications."""
    notes = set()
    recorded = organization.get("project_note_roles", {}).get(project_id, {}).get(role)
    if recorded and (editor.vault / (recorded + ".md")).is_file():
        notes.add(recorded)
    tree = editor.workspaces.catalog(organization)
    where = project_id if role == "overview" else project_id + "/documents"
    titles = (
        {"overview", tree["names"][project_id].casefold()}
        if role == "overview"
        else {"project idea"}
    )
    for web, space in organization["assignments"].items():
        if (
            space != where
            or not web.startswith("owner:")
            or web[6:] in {ident[6:] for ident in notes}
        ):
            continue
        ident = "owner/" + web[6:]
        if (editor.vault / (ident + ".md")).is_file():
            first = editor.notes.get(web[6:])["markdown"].splitlines()[0]
            if first.removeprefix("# ").strip().casefold() in titles:
                notes.add(ident)
    return notes


def wiki_url_document_id(href):
    """Return the canonical document ID encoded in a reader URL."""
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    if f"{url.scheme}://{url.netloc}" != settings.ORIGIN or url.path not in ("", "/"):
        return None
    ids = parse_qs(url.query, keep_blank_values=True).get("id", [])
    if len(ids) != 1:
        return None
    ident = ids[0]
    if ident.startswith("owner:"):
        ident = "owner/" + ident[6:]
    else:
        ident = ident.removeprefix("generated:")
    if (
        not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)*", ident)
        or any(part in (".", "..") for part in ident.split("/"))
        or ident.startswith("owner/")
        and not re.fullmatch(r"owner/[a-f0-9]{32}", ident)
    ):
        return None
    return ident


def inline_wiki_targets(document):
    parser = MarkdownIt("commonmark").enable("table")
    prose_lines = []
    ids = set()
    for token in parser.parse(document):
        if token.type != "inline":
            continue
        # Keep inline Wiki syntax out of code examples, and use the Markdown
        # parser for reader links including reference-style and anchored links.
        visible = re.sub(r"(`+)(.*?)\1", "", token.content)
        prose_lines.append(visible)
        for link in token.children or ():
            if link.type == "link_open":
                ident = wiki_url_document_id(link.attrGet("href") or "")
                if ident:
                    ids.add(ident)
    for match in WIKI_LINK.finditer("\n".join(prose_lines)):
        ident = match[1].strip()
        if (
            not re.fullmatch(r"[\w./-]+", ident)
            or ".." in ident.split("/")
            or ident.startswith("/")
        ):
            raise ValueError("Use a canonical Wiki link target.")
        ids.add(ident)
    return ids


def check_project_role(editor, packet, organization, inline_targets=None):
    from space_tree import ancestor_ids

    tree = editor.workspaces.catalog(organization)
    project_id = next(
        (
            ident
            for ident in ancestor_ids(packet["space"], tree)
            if ident in tree["effective_project_statuses"]
        ),
        None,
    )
    if project_id is None:
        raise ValueError("Choose a dedicated project for structured documentation.")
    role = packet["document_role"]
    if role in ("idea", "overview"):
        note_id = packet.get("target") or "owner/" + packet["create_id"]
        if project_role_notes(editor, project_id, role, organization) - {note_id}:
            raise ValueError(
                "This project already has a note for that role. Resolve its ID and revise it."
            )
    if role == "overview" and "section_map" in packet:
        ideas = project_role_notes(editor, project_id, "idea", organization)
        if len(ideas) > 1:
            raise ValueError("Resolve the duplicate Project idea notes before revising Overview.")
        links = {link["target"] for link in packet["links"]}
        links.update(
            inline_wiki_targets(packet["markdown"]) if inline_targets is None else inline_targets
        )
        if ideas and not ideas.intersection(links):
            expected = next(iter(ideas))
            raise ValueError(
                f"Overview must link to its Project idea. Use a reader URL or [[{expected}|Project idea]]."
            )
    return project_id


def handoff(db, envelope, provider, account, space, editor):
    """Stage a typed contribution for review and return its portable review packet."""
    if (
        set(envelope) != {"schema", "session_id", "title", "items", "links"}
        or envelope["schema"] != "mnemos.handoff/1"
    ):
        raise ValueError("Expected a mnemos.handoff/1 envelope")
    items = envelope["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError("Use 1 to 32 handoff items")
    for item in items:
        if set(item) != {"status", "statement", "evidence"} or item["status"] not in STATUSES:
            raise ValueError("Invalid handoff item")
        if not isinstance(item["evidence"], str) or not 1 <= len(item["evidence"].strip()) <= 1500:
            raise ValueError("Provide an evidence excerpt for each item")
    ident = line(envelope["session_id"], 256)
    store(db, provider, account, space, ident, envelope["title"], envelope, "handoff")
    version = digest([digest([provider, account, ident, "handoff"]), envelope])
    packet = {
        "title": envelope["title"],
        "space": space,
        "links": envelope["links"],
        "claims": [
            {
                "version": version,
                "turn": str(i),
                "quote": item["evidence"],
                "status": item["status"],
                "statement": item["statement"],
            }
            for i, item in enumerate(items, 1)
        ],
    }
    build(db, packet, editor)
    return packet


def checked_path(editor, space, expected=None, *, organization=None):
    from space_tree import ancestor_ids, breadcrumb, space_in_trash

    tree = editor.workspaces.catalog(organization)
    if space not in tree["names"] or space_in_trash(space, tree):
        raise ValueError("Destination space is unavailable")
    path = [list(reversed(list(ancestor_ids(space, tree)))), breadcrumb(space, tree)]
    if expected is not None and path != expected:
        raise ValueError("Destination moved or was renamed. Preview again.")
    return path


def destination(editor, target):
    if isinstance(target, str) and re.fullmatch(r"owner/[0-9a-f]{32}", target):
        editor.require_mutable("owner:" + target[6:])
        return editor.notes.get(target[6:]), "owner:" + target[6:], "personal"
    if (
        not isinstance(target, str)
        or not editable_shared(target)
        or not re.fullmatch(r"[\w.-]+(?:/[\w.-]+)+", target)
        or ".." in target.split("/")
    ):
        raise ValueError("Choose an editable topic or link a protected source")
    web = "generated:" + target
    note = editor.get(web)
    if note.get("read_only"):
        raise ValueError(
            "This legacy source is read-only. Create a standalone note linked to its existing ID."
        )
    if note.get("review", {}).get("state") == "review_needed":
        raise ValueError("Review the updated generated source before appending")
    return (
        {**note, "revision": note.get("revision") or note["review"]["generated_revision"]},
        web,
        note["note_model"]["space"]["space_id"],
    )


def daily_render(markdown):
    """Keep existing citation records portable while keeping the daily body concise."""
    heading, _, section = markdown.partition("## Handoff\n\n")
    claims, _, evidence = section.partition("\n## Evidence\n\n")
    claims, connections_marker, connections = claims.partition("\n## Connections\n\n")
    bullets = []
    for row in claims.splitlines():
        if not row.strip():
            continue
        match = re.fullmatch(r"- \*\*[^\n]+?\*\* — (.+) \[\d+\]", row)
        if not match:
            raise ValueError(
                "Daily activity uses plain claims. Leave quote excerpts in private evidence."
            )
        bullets.append("- " + match[1])
    if not bullets or not evidence or re.search(r"--!?>", claims + evidence):
        raise ValueError("Invalid daily activity citation metadata")
    first = heading.splitlines()[0]
    visible = [first, "", *bullets]
    if connections_marker:
        visible.extend(["", *connections.strip().splitlines()])
    return "\n".join(
        [
            *visible,
            "",
            "<!-- mnemos-daily-sources",
            claims.strip(),
            "",
            "## Evidence",
            "",
            evidence.strip(),
            "-->",
            "",
        ]
    )


def daily_visible(markdown):
    """Show the rendered document in review, with attribution supplied separately."""
    return re.sub(
        r"(?m)^<!-- (?:mnemos-daily-sources\n[\s\S]*?\n-->|mnemos-contribution [0-9a-f]{64} -->)\n*",
        "",
        markdown,
    ).rstrip()


def daily_title(title):
    from datetime import date

    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} — Activity", title):
        raise ValueError("Use YYYY-MM-DD — Activity for a dated Daily note.")
    date.fromisoformat(title[:10])


def build(
    db,
    packet,
    editor,
    *,
    checkpoint_history=False,
    planned_targets=(),
    reviewed_claims=None,
    organization=None,
    reviewed_source=None,
):
    from build_export import SECRET

    required = {"title", "space", "claims", "links"}
    if (
        not required
        <= set(packet)
        <= required
        | {
            "category",
            "target",
            "target_revision",
            "create_id",
            "render_profile",
            "source_storage",
            "layout",
            "section",
            "markdown",
            "document_role",
            "section_map",
            "project_source",
        }
    ):
        raise ValueError("Expected title, space, claims and links")
    title = line(packet["title"], 120)
    space = line(packet["space"], 512)
    profile = packet.get("render_profile")
    project = profile == PROJECT_PROFILE
    standalone = profile == MARKDOWN_PROFILE
    structured = project or standalone
    backend = packet.get("source_storage") == "backend"
    project_source = None
    if packet.get("source_storage") not in (None, "backend") or packet.get(
        "layout", "bullets"
    ) not in ("bullets", "prose"):
        raise ValueError("Unsupported contribution formatting")
    if project:
        if not backend or packet.get("document_role") not in PROJECT_DOC_SECTIONS:
            raise ValueError("Choose a project documentation role.")
        document = project_markdown(packet.get("markdown"), title)
        if "project_source" in packet:
            if re.search(r"^## Project source\s*$", document, re.M | re.I):
                raise ValueError(
                    "The Wiki adds the Project source section from project_source. Remove its manual copy."
                )
            project_source = review_source(editor, packet["project_source"])
            if reviewed_source is not None:
                reviewed_source.update(project_source)
        if "section_map" in packet:
            project_section_coverage(
                document, packet["document_role"], packet["section_map"], packet["claims"]
            )
        if SECRET.search(document):
            raise ValueError("Credential-like text in the material selected for publication")
    elif standalone:
        if (
            not backend
            or writing_profile(checked_path(editor, space, organization=organization)[0])
            != "wiki-writing"
        ):
            raise ValueError("Use the write tool for this destination's standard.")
        document, _ = knowledge_markdown(
            packet.get("markdown"), title, appending=bool(packet.get("target"))
        )
    if structured:
        document_lines = set(document.splitlines())
        inline_targets = inline_wiki_targets(document)
        for ident in sorted(inline_targets - set(planned_targets)):
            web = "owner:" + ident[6:] if ident.startswith("owner/") else "generated:" + ident
            try:
                editor.get(web)
            except (Invalid, ValueError, OSError) as error:
                raise ValueError(
                    f"Linked Wiki note {ident} is unavailable. Resolve the destination again."
                ) from error
        if SECRET.search(document):
            raise ValueError("Credential-like text in the material selected for publication")
    elif profile is not None:
        if profile != DAILY_PROFILE or space != DAILY_SPACE:
            raise ValueError("Invalid rendering profile for this destination")
        daily_title(title)
    state = editor.workspaces.read() if organization is None else organization
    spaces = editor.workspaces.catalog(state)["names"]
    if space not in spaces:
        raise ValueError("Use an existing Wiki space ID")
    if project:
        check_project_role(editor, packet, state, inline_targets)
    if standalone and not packet.get("target"):
        duplicate = duplicate_knowledge_title(editor, title, space, state, packet.get("create_id"))
        if duplicate:
            raise ValueError(
                f"A note with this title already exists in this space ({duplicate}). Resolve it before creating a distinct note."
            )
    claim_limit = 256 if checkpoint_history else PROJECT_MAX_CLAIMS if project else 32
    if not isinstance(packet["claims"], list) or not 1 <= len(packet["claims"]) <= claim_limit:
        suffix = " Split larger drafts into linked notes." if structured else ""
        raise ValueError(f"Use 1 to {claim_limit} claims per note." + suffix)
    category = packet.get("category", "sessions")
    if category not in CATEGORIES:
        raise ValueError("Choose a known Wiki category")
    if "create_id" in packet and (
        {"target", "target_revision"} & packet.keys()
        or not re.fullmatch(r"[0-9a-f]{32}", str(packet["create_id"]))
    ):
        raise ValueError("Invalid planned note ID")
    target = packet.get("target")
    prior_claims = 0
    if "target" in packet or "target_revision" in packet:
        target_note, web, default_space = destination(editor, target)
        actual_space = state["assignments"].get(web, default_space)
        if actual_space != space:
            raise ValueError("Review the current destination space")
        marker = f"<!-- mnemos-contribution {digest(packet)} -->"
        base, found, _ = target_note["markdown"].partition(marker)
        if profile == DAILY_PROFILE and base.splitlines()[0] != "# " + title:
            raise ValueError("Use the existing Daily note title and date when appending.")
        if not re.fullmatch(r"[0-9a-f]{64}", str(packet.get("target_revision", ""))):
            raise ValueError("Supply the target revision")
        if target_note["revision"] != packet["target_revision"] and not found:
            raise ValueError("Target revision changed. Review again")
        if "category" in packet and category != category_for(target, base, state):
            raise ValueError("An append retains the category of its target")
        prior_claims = max((int(m[1]) for m in re.finditer(r"(?m)^- \[(\d+)\] ", base)), default=0)
        rows = [marker, "", f"## {title}", "", "## Handoff", ""]
    else:
        rows = [f"# {title}", "", f"Wiki category: {category}", "", "## Handoff", ""]
    evidence = []
    clean_claims = []
    for claim_index, claim in enumerate(packet["claims"], 1):
        try:
            check_claim_shape(claim, structured=structured, stored=True)
        except ValueError as error:
            raise ValueError(f"Claim {claim_index}: {error}") from error
        record = source(db, claim["version"])
        turn = next((t for t in turns(record) if t["id"] == claim["turn"]), None)
        quote = claim["quote"]
        if not turn:
            raise ValueError(f"Claim {claim_index}: turn does not match a submitted source ID.")
        if not 1 <= len(quote.strip()) <= 1500 or quote not in turn["text"]:
            raise ValueError(
                f"Claim {claim_index}: quote must be an exact excerpt (1–1500 characters) from the selected turn."
            )
        if record["domain"] != space:
            line(
                claim.get("transfer_reason"), 300
            )  # Owner must explicitly review individual cross-domain disclosures.
        if structured:
            statement = claim["statement"]
            if (
                not isinstance(statement, str)
                or not statement.strip()
                or len(statement) > 800
                or statement not in document_lines
            ):
                raise ValueError(
                    f"Claim {claim_index}: statement must match a complete line in the supplied Markdown (up to 800 characters)."
                )
            if "source_file" in claim:
                line(claim["source_file"], 240)
            if "source_locator" in claim:
                if "source_file" not in claim:
                    raise ValueError("Supply a source file with its locator.")
                line(claim["source_locator"], 240)
        else:
            statement = line(claim["statement"], 800)
        if type(claim.get("include_quote", False)) is not bool:
            raise ValueError("include_quote must be a boolean")
        number = prior_claims + len(evidence) + 1
        rows.append(f"- **{claim['status'].capitalize()}** — {statement} [{number}]")
        if backend:
            clean_claims.append(
                statement
                if structured or (not profile and packet.get("layout") == "prose")
                else "- " + statement
            )
            if claim.get("include_quote"):
                raise ValueError("Keep excerpts in the source record for a factual contribution.")
        if claim.get("include_quote"):
            # Plain indented code protects exact source text from Markdown interpretation.
            rows.extend(["", *["    " + chunk for chunk in quote.splitlines()], ""])
        # The canonical citation carries an opaque local reference. Account labels and raw quotes stay private.
        label = line(claim.get("conversation_title", record["title"]), 500)
        turn_id = line(turn["id"], 256)
        if "`" in turn_id or not re.fullmatch(r"[\w.-]+", record["provider"]):
            raise ValueError("Unsupported citation identifier")
        evidence.append(
            f"- [{number}] {line(record['provider'], 64)} · {turn['role']} · {turn['branch']} · "
            f"source `{record['id']}` · turn `{turn_id}` · conversation `{record['source_key']}` · {label}"
        )
    if not isinstance(packet["links"], list) or len(packet["links"]) > (
        64 if checkpoint_history else 16
    ):
        raise ValueError("Use up to 16 links")
    if packet["links"]:
        rows.extend(["", "## Connections", ""])
    clean_links = []
    for link in packet["links"]:
        if set(link) != {"relation", "target", "reason"} or link["relation"] not in RELATIONS:
            raise ValueError("Invalid relation")
        ident = line(link["target"], 512)
        if (
            not re.fullmatch(r"[\w./-]+", ident)
            or ".." in ident.split("/")
            or ident.startswith("/")
        ):
            raise ValueError("Invalid target")
        web = "owner:" + ident[6:] if ident.startswith("owner/") else "generated:" + ident
        if ident not in planned_targets:
            editor.get(web)
        reason = line(link["reason"], 300)
        rows.append(f"- {link['relation']} [[{ident}]] — {reason}")
        clean_links.append(f"- [[{ident}]] — {reason}")
    rows.extend(["", "## Evidence", "", *evidence])
    markdown = "\n".join(rows) + "\n"
    if SECRET.search(markdown):
        raise ValueError("Credential-like text in the material selected for publication")
    if backend:
        refs = conversation_sources(markdown)
        if len(refs) != len(clean_claims):
            raise ValueError("Could not bind all reviewed sources.")
        if reviewed_claims is not None:
            for body, ref, claim in zip(clean_claims, refs, packet["claims"]):
                if structured:
                    ref.update(
                        {
                            key: claim[key]
                            for key in ("source_file", "source_locator")
                            if key in claim
                        }
                    )
                reviewed_claims.append({"line": body, "source": ref})
        if project:
            source_section = (
                "\n## Project source\n\n" + source_markdown(project_source)
                if project_source
                else ""
            )
            return (
                document
                + source_section
                + ("\n## Related notes\n\n" + "\n".join(clean_links) + "\n" if clean_links else "")
            )
        if standalone:
            return document + (
                "\n## Related notes\n\n" + "\n".join(clean_links) + "\n" if clean_links else ""
            )
        parts = []
        if not packet.get("target"):
            parts.append("# " + title)
        section = packet.get("section")
        if section and not profile:
            parts.append("## " + line(section, 120))
        parts.append(
            ("\n\n" if not profile and packet.get("layout") == "prose" else "\n").join(clean_claims)
        )
        if clean_links:
            parts.append("\n".join(clean_links))
        return "\n\n".join(parts) + "\n"
    return daily_render(markdown) if profile else markdown


def register_citations(editor, ident, contribution):
    # Caller holds the owner mutation lock. Prepare attestations before the atomic note write.
    destination = receipt_path(editor.runtime, ident)
    destination.parent.mkdir(exist_ok=True, mode=0o750)
    existing = set(json.loads(destination.read_text())) if destination.exists() else set()
    keys = {key for key, _ in citation_fingerprints(contribution)}
    if not keys:
        raise ValueError("Unable to verify contribution citations")
    if keys <= existing:
        return
    with tempfile.NamedTemporaryFile(dir=destination.parent, mode="w", delete=False) as tmp:
        os.fchmod(tmp.fileno(), 0o640)
        json.dump(sorted(existing | keys), tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, destination)
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_contribution_record(path, record):
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o750)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as temp:
        os.fchmod(temp.fileno(), 0o640)
        json.dump(record, temp, ensure_ascii=False)
        temp.flush()
        os.fsync(temp.fileno())
    try:
        os.replace(temp.name, path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def publish_backend(db, packet, editor, key):
    """Record intent before writing so a retry can complete the same reviewed revision."""
    ident = packet.get("create_id") or digest(["mnemos-reviewed-context-v1", key])[:32]
    target = packet.get("target") or "owner/" + ident
    path = contribution_directory(editor.runtime, target) / (key + ".json")
    saved = None
    if packet.get("target"):
        saved, web, _ = destination(editor, target)
    elif (editor.vault / (target + ".md")).exists():
        saved = editor.notes.get(ident)
    old_body = saved["markdown"] if saved else ""
    if path.exists():
        record = json.loads(path.read_text())
        if saved and hashlib.sha256(old_body.encode()).hexdigest() == record["result_body_hash"]:
            if not packet.get("target"):
                assignment = editor.workspaces.read()["assignments"].get("owner:" + ident)
                if assignment is None:
                    editor.workspaces.assign("owner:" + ident, packet["space"])
                elif assignment != packet["space"]:
                    raise ValueError("Existing note has moved.")
            return finish_backend(db, editor, packet, key, target, saved["revision"], path, record)
        if saved and (record["saved_revision"] or saved["revision"] != record["base_revision"]):
            raise ValueError("The pending contribution no longer matches its reviewed revision.")
    elif saved and not packet.get("target"):
        raise ValueError("A note with this ID already exists. Resolve it and preview an append.")
    claims = []
    fragment = build(db, packet, editor, reviewed_claims=claims)
    if packet.get("target") and packet.get("render_profile") != PROJECT_PROFILE:
        same_intent = {k: v for k, v in packet.items() if k != "target_revision"}
        for row in db.execute(
            "SELECT packet,reviewed_json FROM publications WHERE note=?", (target,)
        ):
            earlier = json.loads(row["reviewed_json"])
            prior = path.with_name(row["packet"] + ".json")
            if {
                k: v for k, v in earlier.items() if k != "target_revision"
            } == same_intent and prior.is_file():
                if fragment.rstrip() in old_body:
                    return {
                        "id": target,
                        "published_revision": saved["revision"],
                        "already_published": True,
                    }
                raise ValueError(
                    "This contribution was manually changed. Review before repeating it."
                )
    merged = (
        old_body.rstrip() + "\n\n" + fragment
        if old_body and packet.get("render_profile") != PROJECT_PROFILE
        else fragment
    )
    if len(merged) > 100000:
        raise ValueError("Note is too long. Create a linked follow-up.")
    result_hash = hashlib.sha256(merged.encode()).hexdigest()
    record = {
        "base_revision": saved["revision"] if saved else None,
        "result_body_hash": result_hash,
        "saved_revision": None,
        "claims": claims,
    }
    save_contribution_record(path, record)
    if not packet.get("target"):
        saved = editor.workspaces.create_note(
            editor.notes, merged, packet["space"], create_id=ident
        )
    elif target.startswith("owner/"):
        saved = editor.notes.save(target[6:], merged, packet["target_revision"])
    else:
        from editor_service import build_generated_overlay, split_note

        _, original = editor.generated(web)
        revision = editor.reviews.save(
            web,
            original,
            build_generated_overlay(split_note(original)[0], merged),
            saved["review"].get("owner_revision"),
            None,
            saved["review"]["generated_revision"],
        )
        saved = {"revision": revision["owner_revision"]}
    return finish_backend(db, editor, packet, key, target, saved["revision"], path, record)


def finish_backend(db, editor, packet, key, target, revision, path, record):
    if packet.get("render_profile") == PROJECT_PROFILE and packet["document_role"] in (
        "idea",
        "overview",
    ):
        state = editor.workspaces.read()
        project_id = check_project_role(editor, packet, state)
        editor.workspaces.bind_project_note(project_id, packet["document_role"], target)
    if not packet.get("target") and packet.get("category", "notes") != "notes":
        web = "owner:" + target[6:]
        labels = editor.workspaces.read().get("labels", {}).get(web, {})
        if not labels.get("category"):
            editor.workspaces.set_labels(
                web, labels.get("aliases", []), labels.get("tags", []), packet["category"]
            )
    if record["saved_revision"] != revision:
        save_contribution_record(path, {**record, "saved_revision": revision})
    db.execute(
        "INSERT INTO publications(packet,note,revision,reviewed_json) VALUES(?,?,?,?)",
        (key, target, revision, json.dumps(packet, ensure_ascii=False)),
    )
    web = "owner:" + target[6:] if target.startswith("owner/") else "generated:" + target
    return {
        "id": target,
        "url": settings.ORIGIN + "/?" + urlencode({"id": web}),
        "published_revision": revision,
        "index_status": "awaiting publication",
    }


def publish(db, packet, editor, confirm=False, expected_path=None):
    # Serialize publication attempts and persist intent before creating the note.
    # A deterministic create-only ID allows resumption across a process failure.
    key = digest(packet)
    if not confirm:
        return {
            "review": build(db, packet, editor),
            "destination_space": packet["space"],
            "reviewed_transfers": [
                {"from": source(db, c["version"])["domain"], "reason": c["transfer_reason"]}
                for c in packet["claims"]
                if "transfer_reason" in c
            ],
            "packet": key,
        }
    db.execute("BEGIN IMMEDIATE")
    prior = db.execute("SELECT note,revision FROM publications WHERE packet=?", (key,)).fetchone()
    if prior:
        return {
            "id": prior["note"],
            "published_revision": prior["revision"],
            "already_published": True,
        }
    with editor.rebuild_lock(), editor.owner_mutation_lock():
        checked_path(editor, packet["space"], expected_path)
        create_id = packet.get("create_id")
        if packet.get("render_profile") == DAILY_PROFILE and not packet.get("target"):
            for web, space in editor.workspaces.read()["assignments"].items():
                if space != DAILY_SPACE or not web.startswith("owner:") or web[6:] == create_id:
                    continue
                path = editor.vault / "owner" / (web[6:] + ".md")
                if (
                    path.is_file()
                    and editor.notes.get(web[6:])["markdown"].splitlines()[0]
                    == "# " + packet["title"]
                ):
                    raise ValueError(
                        "That Daily note already exists. Resolve it and preview an append."
                    )
        if packet.get("source_storage") == "backend":
            return publish_backend(db, packet, editor, key)
        markdown = build(db, packet, editor)
        if packet.get("target"):
            target = packet["target"]
            saved, _, _ = destination(editor, target)
            same_intent = {k: v for k, v in packet.items() if k != "target_revision"}
            for previous in db.execute(
                "SELECT reviewed_json FROM publications WHERE note=?", (target,)
            ):
                earlier = json.loads(previous[0])
                if {k: v for k, v in earlier.items() if k != "target_revision"} != same_intent:
                    continue
                marker = "<!-- mnemos-contribution " + digest(earlier) + " -->"
                if marker not in saved["markdown"]:
                    continue
                earlier_text = build(db, earlier, editor)
                if earlier_text in saved["markdown"]:
                    return {
                        "id": target,
                        "published_revision": saved["revision"],
                        "already_published": True,
                    }
                raise ValueError(
                    "This contribution was manually changed. Review the destination before repeating it."
                )
        ident = packet.get("create_id") or digest(["mnemos-reviewed-context-v1", key])[:32]
        target = packet.get("target") or "owner/" + ident
        register_citations(editor, target, markdown)
        if not target.startswith("owner/"):
            from editor_service import build_generated_overlay, split_note

            saved, web, _ = destination(editor, target)
            marker = markdown.splitlines()[0]
            if marker not in saved["markdown"]:
                _, original = editor.generated(web)
                merged = saved["markdown"].rstrip() + "\n\n" + markdown
                if len(merged) > 100000:
                    raise ValueError("Topic is too long. Link a follow-up note.")
                # Same owner lock as browser edits, held across the revision check and write.
                state = editor.reviews.save(
                    web,
                    original,
                    build_generated_overlay(split_note(original)[0], merged),
                    saved["review"].get("owner_revision"),
                    None,
                    saved["review"]["generated_revision"],
                )
                saved["revision"] = state["owner_revision"]
            elif not saved["markdown"].endswith(markdown):
                raise ValueError("Stored contribution differs. Review before retrying")
            db.execute(
                "INSERT INTO publications(packet,note,revision,reviewed_json) VALUES(?,?,?,?)",
                (key, target, saved["revision"], json.dumps(packet, ensure_ascii=False)),
            )
            return {
                "id": target,
                "published_revision": saved["revision"],
                "index_status": "awaiting publication",
            }
        ident = target[6:]
        if packet.get("target"):
            saved = editor.notes.get(ident)
            if markdown.splitlines()[0] in saved["markdown"]:
                if not saved["markdown"].endswith(markdown):
                    raise ValueError("Stored contribution differs. Review before retrying")
            else:
                saved = editor.notes.save(
                    ident, saved["markdown"].rstrip() + "\n\n" + markdown, packet["target_revision"]
                )
        elif (editor.vault / "owner" / (ident + ".md")).exists():
            saved = editor.notes.get(ident)
            if saved["markdown"] != markdown:
                raise ValueError("Existing note differs. Review it before retrying")
            assignment = editor.workspaces.read()["assignments"].get("owner:" + ident)
            if assignment is None:
                editor.workspaces.assign("owner:" + ident, packet["space"])
            elif assignment != packet["space"]:
                raise ValueError("Existing note has moved")
        else:
            saved = editor.workspaces.create_note(
                editor.notes, markdown, packet["space"], create_id=ident
            )
        db.execute(
            "INSERT INTO publications(packet,note,revision,reviewed_json) VALUES(?,?,?,?)",
            (key, "owner/" + ident, saved["revision"], json.dumps(packet, ensure_ascii=False)),
        )
    return {
        "id": "owner/" + ident,
        "published_revision": saved["revision"],
        "index_status": "awaiting publication",
    }


@contextmanager
def input_file(path):
    if str(path) != "-":
        yield path
        return
    with tempfile.NamedTemporaryFile() as temporary:
        shutil.copyfileobj(sys.stdin.buffer, temporary, length=1024 * 1024)
        temporary.flush()
        yield Path(temporary.name)


def main():
    os.umask(0o027)  # Match the editor service so the publisher can read canonical notes.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", type=Path, default=Path("./runtime/continuity-private/evidence.sqlite")
    )
    parser.add_argument("--root", type=Path, default=Path("."))
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("import")
    ingest.add_argument("file", type=Path)
    ingest.add_argument("--provider", default="chatgpt")
    ingest.add_argument("--account", required=True)
    ingest.add_argument("--space", required=True)
    ingest.add_argument(
        "--kind",
        choices=("conversations", "memory", "session", "native", "portable"),
        default="conversations",
    )
    ingest.add_argument("--source-id")
    stage = sub.add_parser("stage-handoff")
    stage.add_argument("packet", type=Path)
    stage.add_argument("--provider", required=True)
    stage.add_argument("--account", required=True)
    stage.add_argument("--space", required=True)
    sub.add_parser("archive-evidence", help="Stream a private SQLite backup to a protected file")
    sub.add_parser("spaces")
    add_space = sub.add_parser(
        "create-space",
        help="Create a named subspace; a child of horizon/projects gets the project sections",
    )
    add_space.add_argument("--parent", required=True)
    add_space.add_argument("--name", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--account")
    candidates = sub.add_parser("suggest")
    candidates.add_argument("--account", required=True)
    candidates.add_argument("--version")
    candidates.add_argument("--after", type=int, default=0)
    candidates.add_argument("--limit", type=int, default=20)
    upload = sub.add_parser(
        "attach-file",
        help="Copy an explicitly selected file to Wiki attachment storage from standard input",
    )
    upload.add_argument("--name", required=True)
    upload.add_argument("--size", type=int, required=True)
    locate = sub.add_parser(
        "locate", help="Resolve an opaque conversation handle to the original local source identity"
    )
    locate.add_argument("conversation_id")
    show = sub.add_parser("show")
    show.add_argument("version")
    show.add_argument("--turn")
    audit = sub.add_parser("evidence")
    audit.add_argument("note", help="Canonical owner/ note ID")
    dest = sub.add_parser("target-base", help="Get an editable topic's current revision and space")
    dest.add_argument("note")
    prep = sub.add_parser(
        "prepare-session",
        help="Translate the owner's selected destination and lifecycle into a revision-bound checkpoint packet",
    )
    prep.add_argument("version")
    prep.add_argument("--title", required=True)
    prep.add_argument("--category", choices=tuple(CATEGORIES), required=True)
    prep.add_argument("--topic", action="append", required=True)
    prep.add_argument("--status", choices=("ongoing", "resolved", "reopened"), required=True)
    prep.add_argument(
        "--coverage", choices=("visible conversation", "partial context"), required=True
    )
    base = sub.add_parser(
        "checkpoint-base",
        help="Find the stable session note and current revision for a new checkpoint",
    )
    base.add_argument("version")
    for cmd in ("review", "publish", "review-session", "publish-session"):
        review = sub.add_parser(cmd)
        review.add_argument("packet", type=Path)
        if cmd in ("publish", "publish-session"):
            review.add_argument("--approve", required=True, metavar="REVIEW_DIGEST")
    args = parser.parse_args()
    with database(args.db) as db:
        if args.command == "archive-evidence":
            if sys.stdout.isatty():
                raise ValueError("Redirect the private archive into a protected file")
            archive_evidence(db, sys.stdout.buffer)
            return
        if args.command == "import":
            from workspaces import Workspaces

            spaces = Workspaces(args.root / "runtime").catalog()["names"]
            if args.space not in {"personal", "generated", *spaces}:
                raise ValueError("Use an existing space ID from the spaces command")
            if (
                str(args.file) == "-"
                and args.kind not in ("conversations", "native", "portable")
                and not args.source_id
            ):
                raise ValueError("Use --source-id for a streamed session or memory")
            with input_file(args.file) as path:
                result = import_file(
                    db, path, args.account, args.space, args.provider, args.kind, args.source_id
                )
        elif args.command == "create-space":
            from workspaces import Workspaces

            result = Workspaces(args.root / "runtime").create(args.name, args.parent)
        elif args.command == "spaces":
            from workspaces import Workspaces

            result = {row["id"]: row["path"] for row in Workspaces(args.root / "runtime").public()}
        elif args.command == "suggest":
            result = suggestions(db, args.account, args.limit, args.after, args.version)
        elif args.command == "list":
            result = [
                dict(r)
                for r in db.execute(
                    """SELECT id, provider,account,domain,title,kind,received
                FROM versions WHERE (? IS NULL OR account=?) ORDER BY received DESC,rowid DESC""",
                    (args.account, args.account),
                )
            ]
        elif args.command == "target-base":
            from editor_service import Editor

            editor = Editor(args.root, "local-owner")
            note, web, space = destination(editor, args.note)
            result = {
                "target": args.note,
                "target_revision": note["revision"],
                "space": editor.workspaces.read()["assignments"].get(web, space),
            }
        elif args.command in ("checkpoint-base", "prepare-session"):
            from editor_service import Editor

            editor = Editor(args.root, "local-owner")
            ident = digest(["mnemos-session", source(db, args.version)["source_key"]])[:32]
            result = {
                "id": "owner/" + ident,
                "base_revision": editor.notes.get(ident)["revision"]
                if (editor.vault / "owner" / (ident + ".md")).exists()
                else None,
            }
            if args.command == "prepare-session":
                summary = json.load(sys.stdin)
                if not isinstance(summary, dict) or not {"claims"} <= set(summary) <= {
                    "claims",
                    "links",
                    "files",
                    "branch_change",
                }:
                    raise ValueError(
                        "Supply claims and optional links, files, or branch_change on standard input"
                    )
                result = {
                    "base_revision": result["base_revision"],
                    "space": source(db, args.version)["domain"],
                    "version": args.version,
                    "title": args.title,
                    "topic": args.topic,
                    "category": args.category,
                    "status": args.status,
                    "coverage": args.coverage,
                    "links": [],
                    **summary,
                    "claims": [{**c, "version": args.version} for c in summary["claims"]],
                }
                from checkpoints import checkpoint

                checkpoint(db, result, editor)
        elif args.command == "evidence":
            receipts = db.execute(
                "SELECT reviewed_json FROM publications WHERE note=? ORDER BY rowid", (args.note,)
            ).fetchall()
            if not receipts:
                raise ValueError("No private review receipt for this note")
            result = (
                json.loads(receipts[0][0])
                if len(receipts) == 1
                else {"contributions": [json.loads(r[0]) for r in receipts]}
            )
        elif args.command == "attach-file":
            from editor_service import Editor
            from attachments import save_stream

            editor = Editor(args.root, "local-owner")
            with editor.owner_mutation_lock():
                result = save_stream(editor.attachments, args.name, sys.stdin.buffer, args.size)
        elif args.command == "locate":
            result = [
                dict(row)
                for row in db.execute(
                    "SELECT provider,account,domain,external_id,title,id AS version,source_updated FROM versions WHERE source_key=? ORDER BY source_updated DESC,rowid DESC",
                    (args.conversation_id,),
                )
            ]
        elif args.command == "show":
            result = [
                t if args.turn else {k: v for k, v in t.items() if k != "text"}
                for t in turns(source(db, args.version))
                if not args.turn or t["id"] == args.turn
            ]
        else:
            from editor_service import Editor

            packet = (
                json.load(sys.stdin)
                if str(args.packet) == "-"
                else json.loads(args.packet.read_text())
            )
            editor = Editor(args.root, "local-owner")
            if args.command in ("review-session", "publish-session"):
                from checkpoints import checkpoint

                result = checkpoint(db, packet, editor, getattr(args, "approve", None))
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return
            if args.command == "stage-handoff":
                result = handoff(db, packet, args.provider, args.account, args.space, editor)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return
            if args.command == "publish" and args.approve != digest(packet):
                raise ValueError("Review the current packet and use its exact digest")
            result = publish(db, packet, editor, args.command == "publish")
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
