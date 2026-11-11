"""Format clear code references for display, leaving canonical note text intact."""

import hashlib
import json
import re
from functools import lru_cache

from markdown_it import MarkdownIt

from note_identity import contribution_directory

# Only distinguish clear literals in prose. Fences and ambiguous snippets
# require the author to choose how the material should render.
CODE_REFERENCE = re.compile(
    r"(?<![\w./@:-])(?:"
    r"(?:get|list|add|ingest|resume|create|rename|commit|preview|cancel|read|search|fetch)_wiki(?:_[a-z][a-z0-9_]*)?"
    r"|get_project_documentation_standard|resolve_destination|add_wiki_todo|list_wiki_todos"
    r"|section_map|source_file|source_locator|project_source|expected_revision|wiki_revision|document_id|space_id|docs_path|file_id|ingestion_id"
    r"|(?:\.{1,2}/|/)(?:[\w.-]+/)*[\w.-]+[\w]"
    r"|(?:[\w.-]+/)*[\w-][\w.-]*\.(?:py|sh|ps1|js|ts|toml|yaml|yml|json|ini|conf|md|service|timer)"
    r"|--[a-z][a-z0-9-]*"
    r"|systemctl|journalctl|sqlite3"
    r")(?![\w/-]|\.[\w])"
)
# Entire Markdown links and URLs are deliberately skipped. For lines with an
# unmatched code delimiter, leave the author’s line alone.
PROTECTED = re.compile(r"(`+).*?\1(?!`)|https?://\S+")
PARSER = MarkdownIt("commonmark", {"html": True}).enable(["table"])


def agent_created(runtime, ident, revision, markdown):
    if not revision:
        return False
    # Direct To Do creation assigns a content-derived ID.
    todo_key = hashlib.sha256(("mnemos/wiki/todo/1\0" + markdown).encode()).hexdigest()[:32]
    if ident == "owner/" + todo_key:
        return True
    revisions = {}
    for path in contribution_directory(runtime, ident).glob("*.json"):
        try:
            record = json.loads(path.read_text())
            if not isinstance(record, dict) or "base_revision" not in record:
                continue
            saved, base = record.get("saved_revision"), record["base_revision"]
            if isinstance(saved, str) and (base is None or isinstance(base, str)):
                revisions[saved] = base
        except (OSError, ValueError, TypeError):
            continue
    # An existing owner note may have an agent contribution. Only a complete
    # receipt chain back to agent creation proves ownership of the whole body.
    while revision in revisions:
        revision = revisions.pop(revision)
        if revision is None:
            return True
    return False


def should_format(runtime, ident, revision, markdown, kind=None):
    if ident.startswith("owner/"):
        return agent_created(runtime, ident, revision, markdown)
    if kind in {"memory", "session", "cron-archive"} or ident.startswith(
        ("memory/", "sessions/", "cron-archives/")
    ):
        return False
    overlay = hashlib.sha256(("generated:" + ident).encode()).hexdigest() + ".json"
    return not (runtime / "editor-overlays" / overlay).exists()


def format_code_references(markdown):
    if not CODE_REFERENCE.search(markdown):
        return markdown
    source_lines = markdown.splitlines(keepends=True)
    approved = set()
    previous = None
    for node in PARSER.parse(markdown):
        if node.type == "inline" and node.map and previous != "heading_open":
            approved.update(range(*node.map))
        previous = node.type
    for index in approved:
        original = source_lines[index]
        if any(mark in original for mark in ("[", "<", "\\")):
            continue
        chunks = []
        offset = 0
        for protected in PROTECTED.finditer(original):
            chunks.append(original[offset : protected.start()])
            chunks.append(protected[0])
            offset = protected.end()
        chunks.append(original[offset:])
        if any("`" in piece for piece in chunks[::2]):
            continue
        chunks[::2] = [
            CODE_REFERENCE.sub(lambda match: f"`{match[0]}`", piece) for piece in chunks[::2]
        ]
        source_lines[index] = "".join(chunks)
    return "".join(source_lines)


@lru_cache(maxsize=4)
def load_diagram_overrides(path, modified):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def display_diagrams(runtime, ident, markdown):
    path = runtime / "diagram-render-overrides.json"
    try:
        rows = load_diagram_overrides(path, path.stat().st_mtime_ns).get(ident)
    except OSError:
        return markdown
    if not isinstance(rows, dict):
        return markdown
    replacements = []
    lines = markdown.splitlines(keepends=True)
    for token in PARSER.parse(markdown):
        if (
            token.type != "fence"
            or token.info.strip().casefold() not in ("text", "ascii", "")
            or not token.map
        ):
            continue
        source = token.content.rstrip()
        key = hashlib.sha256(source.encode()).hexdigest()
        diagram = rows.get(key)
        if isinstance(diagram, str):
            start, end = token.map
            # Keep the exact old diagram with the new rendering. Use a longer
            # delimiter so a literal fence in the original stays as text.
            fence = "~" * (1 + max([2, *map(len, re.findall(r"~+", source + diagram))]))
            snippet = f"{fence}mermaid\n{diagram.rstrip()}\n{fence}\n\n{fence}diagram-source\n{source}\n{fence}\n"
            replacements.append((start, end, snippet))
    for start, end, snippet in reversed(replacements):
        lines[start:end] = [snippet]
    return "".join(lines)


def display_markdown(runtime, ident, revision, markdown, kind=None):
    if CODE_REFERENCE.search(markdown) and should_format(runtime, ident, revision, markdown, kind):
        markdown = format_code_references(markdown)
    return display_diagrams(runtime, ident, markdown)
