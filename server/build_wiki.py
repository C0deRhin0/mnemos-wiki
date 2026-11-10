#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import html
import os
import secrets
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import bleach
from markdown_it import MarkdownIt
from note_identity import note_provenance
from wiki_code_format import display_markdown
from wiki_common import parse_scalar_or_json, wikilink_rule

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = PROJECT_ROOT / "dist"
DATA_DIR = PROJECT_ROOT / "site-data"
ASSET_DIR = PROJECT_ROOT / "src" / "assets"
FAVICON_DIR = PROJECT_ROOT / "src" / "favicons" / "wiki"
TZ = ZoneInfo("Asia/Manila")
GENERATED_AT = datetime.now(TZ)
GENERATED_LABEL = GENERATED_AT.strftime("%Y-%m-%d %H:%M:%S") + " PHT"

REDACTION_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I), "Bearer [REDACTED]"),
    (
        re.compile(
            r"(?i)\b(api[_ -]?key|token|secret|password|cookie|authorization)\b\s*[:=]\s*[^\s,;]+"
        ),
        lambda m: f"{m.group(1)}: [REDACTED]",
    ),
    (re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-.]+\.[A-Za-z0-9_\-.]+"), "[REDACTED_JWT]"),
    (re.compile(r"\bsk-[A-Za-z0-9]{12,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9-]{12,})\b"), "[REDACTED_SLACK_TOKEN]"),
    (
        re.compile(
            r"-----BEGIN [A-Z ]+ PRIVATE KEY-----.*?-----END [A-Z ]+ PRIVATE KEY-----", re.S
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r'(?i)chat_id["\']?\s*[:=]\s*["\']?\d{6,}["\']?'), "chat_id: [REDACTED]"),
    (re.compile(r'(?i)user_id["\']?\s*[:=]\s*["\']?\d{6,}["\']?'), "user_id: [REDACTED]"),
]


def redact(text: str) -> str:
    for pattern, replacement in REDACTION_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def clean(text: str, limit: int | None = None) -> str:
    text = redact(re.sub(r"\s+", " ", text).strip())
    return text[: limit - 1].rstrip() + "…" if limit and len(text) > limit else text


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def metadata_for(path: Path, status: str, reason: str) -> dict:
    if not path.exists():
        return {"path": str(path), "status": "missing", "reason": reason}
    stat = path.stat()
    return {
        "path": str(path),
        "status": status,
        "reason": reason,
        "size_bytes": stat.st_size,
        "last_modified": datetime.fromtimestamp(stat.st_mtime, TZ).isoformat(),
    }


def strip_frontmatter(markdown: str) -> tuple[dict, str]:
    fm: dict[str, str] = {}
    body = markdown
    if markdown.startswith("---"):
        end = markdown.find("\n---", 3)
        if end != -1:
            raw = markdown[3:end].strip()
            body = markdown[end + 4 :].lstrip()
            for line in raw.splitlines():
                if ":" in line:
                    key, _, value = line.partition(":")
                    fm[key.strip()] = value.strip()
    return fm, body


def note_title(path: Path, frontmatter: dict, body: str) -> str:
    if frontmatter.get("title"):
        value = parse_scalar_or_json(frontmatter["title"])
        return clean(value if isinstance(value, str) else frontmatter["title"], 120)
    for line in body.splitlines():
        if line.startswith("# "):
            return clean(line[2:], 120)
    return path.stem.replace("-", " ").title()


def markdown_excerpt(body: str, limit: int = 280) -> str:
    text = re.sub(r"```.*?```", " ", body, flags=re.S)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.M)
    text = re.sub(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", r"\1", text)
    text = re.sub(r"\[[^\]]+\]\([^)]+\)", " ", text)
    text = re.sub(r"[-*]\s+", " ", text)
    return clean(text, limit)


def vault_note_id(path: Path) -> str:
    return str(path.relative_to(PROJECT_ROOT / "vault")).replace("\\", "/").replace(".md", "")


def read_vault_notes(folder: str | None = None) -> list[dict]:
    vault = PROJECT_ROOT / "vault"
    from wiki_common import iter_vault_markdown

    notes: list[dict] = []
    if not vault.exists():
        return notes
    for path in iter_vault_markdown(vault):
        rel = path.relative_to(vault)
        rel_str = rel.as_posix()
        if folder and rel.parts[0] != folder:
            continue
        from wiki_effective import read_effective_markdown

        text = read_effective_markdown(path, vault)
        fm, body = strip_frontmatter(text)
        notes.append(
            {
                "id": vault_note_id(path),
                "path": rel_str,
                "html": "vault/" + rel_str.replace(".md", ".html"),
                "title": note_title(path, fm, body),
                "type": fm.get("type", rel.parts[0].rstrip("s") if rel.parts else "note").strip(
                    '"'
                ),
                "body": body,
                "revision": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "excerpt": markdown_excerpt(body),
                "updated": fm.get("updated", ""),
            }
        )
    notes.sort(key=lambda n: (n.get("updated") or "", n["title"]), reverse=True)
    return notes


def wikilink_href(target: str, prefix: str) -> str:
    path, _, fragment = target.partition("#")
    suffix = "#" + fragment if re.fullmatch(r"heading-[a-z0-9-]+", fragment) else ""
    return prefix + "vault/" + quote(path.removesuffix(".md") + ".html", safe="/-_.") + suffix


def add_task_list_markup(rendered_html: str) -> str:
    def repl(match: re.Match[str]) -> str:
        checked = match.group(1).lower() == "x"
        attrs = ' type="checkbox" disabled'
        if checked:
            attrs += " checked"
        return f'<li class="task-list-item"><input class="task-list-item-checkbox"{attrs}> '

    return re.sub(r"<li>\[([ xX])\]\s+", repl, rendered_html)


ALLOWED_MARKDOWN_HTML_TAGS = frozenset(
    {
        "a",
        "abbr",
        "b",
        "blockquote",
        "br",
        "code",
        "del",
        "details",
        "div",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "i",
        "img",
        "input",
        "kbd",
        "li",
        "mark",
        "ol",
        "p",
        "pre",
        "s",
        "small",
        "span",
        "strong",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
    }
)

ALLOWED_MARKDOWN_HTML_ATTRS = {
    "a": ["href", "title"],
    "img": ["alt", "src", "title"],
    "input": ["checked", "class", "disabled", "type"],
    "li": ["class"],
    "code": ["class"],
    "th": ["align"],
    "td": ["align"],
    "details": ["open"],
    "*": ["id"],
}


def sanitize_rendered_markdown(rendered_html: str) -> str:
    """Allow useful embedded Markdown HTML while removing scripts/events/styles."""
    return bleach.clean(
        rendered_html,
        tags=ALLOWED_MARKDOWN_HTML_TAGS,
        attributes=ALLOWED_MARKDOWN_HTML_ATTRS,
        protocols=["http", "https", "mailto"],
        strip=True,
    )


def simple_markdown_to_html(markdown: str, prefix: str = "") -> str:
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    md.inline.ruler.before(
        "link", "wiki_link", wikilink_rule(lambda target: wikilink_href(target, prefix))
    )
    env: dict = {}
    tokens = md.parse(markdown, env)
    # The page header owns level one; preserve all other document levels.
    for token in tokens:
        if token.type in ("heading_open", "heading_close") and token.tag == "h1":
            token.tag = "h2"
    rendered = md.renderer.render(tokens, md.options, env)
    safe = sanitize_rendered_markdown(add_task_list_markup(rendered)).strip()
    safe = re.sub(
        r"<table(?=[ >])",
        '<div class="wiki-table-scroll" tabindex="0" role="region" aria-label="Scrollable table"><table',
        safe,
    )
    return safe.replace("</table>", "</table></div>")


def load_graph_data() -> dict:
    for graph_path in [
        PROJECT_ROOT / "vault" / "_meta" / "graph.json",
        DATA_DIR / "graph.json",
        DIST_DIR / "assets" / "graph.json",
    ]:
        if graph_path.exists():
            return json.loads(read_text(graph_path))
    return {"stats": {"notes": 0, "links": 0}, "nodes": [], "links": [], "broken_links": []}


def graph_legend(nodes: list[dict]) -> list[tuple[str, str, int]]:
    colors = {
        "memory": "#b07cff",
        "document": "#20d5a6",
        "session": "#34d2eb",
        "project": "#ff8a4a",
        "decision": "#ffb86c",
        "entity": "#5eea7b",
        "note": "#c7c9d1",
        "cluster": "#f3f4f6",
    }
    grouped: dict[str, int] = {}
    for node in nodes:
        kind = node.get("type", "note")
        grouped[kind] = grouped.get(kind, 0) + 1
    return [(kind, colors.get(kind, "#c7c9d1"), count) for kind, count in sorted(grouped.items())]


def render_graph() -> str:
    graph = load_graph_data()
    stats = graph.get("stats", {})
    legend = "".join(
        f'<button class="pill" data-type="{esc(kind)}"><span class="dot" style="background:{esc(color)}"></span><span>{esc(kind)}</span><span class="count">{count}</span></button>'
        for kind, color, count in graph_legend(graph.get("nodes", []))
    )
    return f"""
<section class="graph-shell" hidden>
  <button class="graph-brand" id="graph-brand" type="button" aria-label="Center graph on Mnemos">
    <span class="brand-title">Mnemos Wiki</span>
  </button>
  <a class="wiki-editor-entry" href="/">Library</a>
  <div class="graph-control-panel" aria-label="Graph settings">
    <div class="graph-stats">
      <span class="pill">{stats.get("notes", 0)} notes</span>
      <span class="pill">{stats.get("links", 0)} links</span>
      <span class="pill">{len(graph.get("broken_links", []))} broken</span>
    </div>
    <div class="control-box" id="graph-layouts">
      <span class="control-label">Layout</span>
      <button class="pill active" data-layout="macro">MACRO</button>
      <button class="pill" data-layout="micro">MICRO</button>
    </div>
    <div class="control-box" id="graph-rendering">
      <span class="control-label">Rendering</span>
      <button class="pill active" data-rendering="2d">2D</button>
      <button class="pill" data-rendering="3d">3D</button>
    </div>
    <div class="control-box" id="graph-movement">
      <span class="control-label">Movement</span>
      <button class="pill active" data-movement="on">ON</button>
      <button class="pill" data-movement="off">OFF</button>
    </div>
    <div class="control-box" id="graph-titles">
      <span class="control-label">Titles</span>
      <button class="pill active" data-titles="on">ON</button>
      <button class="pill" data-titles="off">OFF</button>
    </div>
    <div class="control-box filter-popover" id="graph-filter-popover">
      <button class="pill" id="filter-toggle" type="button" aria-label="Filters" title="Filters" aria-expanded="false" aria-controls="graph-filters"><svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M3 6h18M6 12h12m-9 6h6"/></svg><span>Filters</span></button>
      <div class="filter-menu" id="graph-filters" role="menu">
        <button class="pill active" data-type="all">All</button>
        {legend}
      </div>
    </div>
  </div>
  <div class="graph-wrap">
    <canvas id="knowledge-graph-3d" aria-hidden="true"></canvas>
    <canvas id="knowledge-graph"></canvas>
    <div class="graph-status" id="graph-status">Loading graph data...</div>
    <div class="graph-hint">Drag canvas · scroll to zoom · click node for content · nodes stay draggable</div>
  </div>
  <aside class="graph-detail" id="graph-detail" aria-live="polite"></aside>
</section>
"""


def render_index(body: str, manifest: dict) -> None:
    html_doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex,nofollow,noarchive">
  <title>Mnemos Wiki</title>
  <link rel="stylesheet" href="assets/site.css?v={int(GENERATED_AT.timestamp())}">
  <link rel="stylesheet" href="assets/reader-layout.css?v={int(GENERATED_AT.timestamp())}">
</head>
<body class="graph-home">
  {body}
  <noscript><p><a href="/wiki-editor/">Open Mnemos Wiki Library</a></p></noscript>
  <script src="assets/app.js?v={int(GENERATED_AT.timestamp())}"></script>
  <script defer src="assets/wiki-diagrams.js?v={int(GENERATED_AT.timestamp())}"></script>
</body>
</html>
"""
    (DIST_DIR / "index.html").write_text(html_doc, encoding="utf-8")


def render_note_page(note: dict, manifest: dict) -> None:
    prefix = "../" * note["html"].count("/")
    source = PROJECT_ROOT / "vault" / note["path"]
    note_id = note.get("id") or vault_note_id(source)
    provenance = note_provenance(note_id, note["type"])
    source_label = {
        "owner-authored": "Owner-authored note",
        "generated-summary": "System-generated summary",
        "source-record": "Generated source record",
    }[provenance]
    metadata = [source_label, note["type"], note["path"]]
    if note.get("updated"):
        metadata.append("Updated " + note["updated"])
    metadata.append("Published " + GENERATED_LABEL)
    from wiki_effective import read_effective_markdown

    body = (
        note["body"]
        if "body" in note
        else strip_frontmatter(read_effective_markdown(source, PROJECT_ROOT / "vault"))[1]
    )
    body = display_markdown(
        PROJECT_ROOT / "runtime", note_id, note.get("revision"), body, note["type"]
    )
    title_anchor = ""
    first, _, remainder = body.lstrip().partition("\n")
    if first.startswith("# ") and first[2:].strip() == note["title"].strip():
        slug = re.sub("[^a-z0-9]+", "-", note["title"].lower()).strip("-") or "section"
        title_anchor = f' id="heading-{slug}"'
        body = remainder
    body_html = simple_markdown_to_html(body, prefix)
    html_doc = f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="noindex,nofollow,noarchive">
  <title>{esc(note["title"])} - Mnemos Wiki</title>
  <meta name="mnemos-revision" content="{esc(note.get("revision", ""))}">
  <link rel="stylesheet" href="{prefix}assets/site.css?v={int(GENERATED_AT.timestamp())}">
  <link rel="stylesheet" href="{prefix}assets/reader-layout.css?v={int(GENERATED_AT.timestamp())}">
</head>
<body class="note-page">
  <div class="note-topbar">
    <a class="note-brand" href="{prefix}index.html">Mnemos Wiki</a>
    <a class="pill" href="/wiki-editor/?id={quote(("owner:" + note_id[6:] if note_id.startswith("owner/") else "generated:" + note_id), safe="")}">Open in workspace ↗</a>
    <button class="note-close pill" id="note-close" type="button" data-return-default="{prefix}index.html">Close</button>
  </div>
  <main class="note-main wiki-reader">
    <header class="wiki-reader-header">
      <h1{title_anchor}>{esc(note["title"])}</h1>
      <p class="wiki-reader-meta">{esc(" · ".join(metadata))}</p>
    </header>
    <div class="wiki-reader-grid">
      <article class="markdown-note wiki-reader-body">{body_html}</article>
    </div>
  </main>
  <script src="{prefix}assets/app.js?v={int(GENERATED_AT.timestamp())}"></script>
  <script defer src="{prefix}assets/wiki-diagrams.js?v={int(GENERATED_AT.timestamp())}"></script>
</body>
</html>
'''
    output_path = DIST_DIR / note["html"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(html_doc, encoding="utf-8")


def render_vault_note_pages(manifest: dict, notes: list[dict] | None = None) -> int:
    count = 0
    for note in notes if notes is not None else read_vault_notes():
        render_note_page(note, manifest)
        count += 1
    return count


def clear_directory_contents(path: Path) -> None:
    """Empty a generated directory without replacing its inode.

    The live Caddy container bind-mounts ``dist/``. Deleting and recreating the
    directory leaves the running container attached to the old deleted inode,
    causing the wiki to serve 404s until the container is recreated.
    """
    path.mkdir(parents=True, exist_ok=True)
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def session_count_metadata() -> dict:
    """Separate rendered notes from observed captured sessions when known."""
    return {
        "rendered_session_note_count": len(read_vault_notes("sessions")),
        "captured_session_count": None,
    }


def build_snapshot() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DIST_DIR / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ASSET_DIR / "site.css", DIST_DIR / "assets" / "site.css")
    shutil.copy2(ASSET_DIR / "reader-layout.css", DIST_DIR / "assets" / "reader-layout.css")
    shutil.copy2(ASSET_DIR / "app.js", DIST_DIR / "assets" / "app.js")
    for asset in ("wiki-diagrams.js", "wiki-diagram-frame.html", "wiki-diagram-frame.js"):
        shutil.copy2(ASSET_DIR / asset, DIST_DIR / "assets" / asset)
    shutil.copytree(ASSET_DIR / "vendor", DIST_DIR / "assets" / "vendor", dirs_exist_ok=True)
    if FAVICON_DIR.exists():
        shutil.copytree(FAVICON_DIR, DIST_DIR / "favicons", dirs_exist_ok=True)
        favicon = FAVICON_DIR / "favicon.ico"
        if favicon.exists():
            shutil.copy2(favicon, DIST_DIR / "favicon.ico")

    graph_source = PROJECT_ROOT / "vault" / "_meta" / "graph.json"
    if graph_source.exists():
        shutil.copy2(graph_source, DIST_DIR / "assets" / "graph.json")
        shutil.copy2(graph_source, DATA_DIR / "graph.json")

    vault_notes = read_vault_notes()
    graph_stats = load_graph_data().get("stats", {})
    manifest = {
        "generated_at": GENERATED_AT.isoformat(),
        "timezone": "Asia/Manila",
        "purpose": "Graph-first private archive for memories, documents, session summaries, projects, decisions, research, entities, and cross-links.",
        "sources": ["vault"],
    }
    session_counts = session_count_metadata()
    build_summary = {
        "generated_at": manifest["generated_at"],
        "vault_notes": len(vault_notes),
        "memory_notes": len(read_vault_notes("memory")),
        "document_notes": len(read_vault_notes("documents")),
        "rendered_session_note_count": session_counts["rendered_session_note_count"],
        "captured_session_count": session_counts["captured_session_count"],
        "project_notes": len(read_vault_notes("projects")),
        "decision_notes": len(read_vault_notes("decisions")),
        "research_notes": len(read_vault_notes("research")),
        "entity_notes": len(read_vault_notes("entities")),
        "graph_stats": graph_stats,
    }
    (DATA_DIR / "provenance_manifest.json").write_text(
        json.dumps(manifest, indent=2), encoding="utf-8"
    )
    (DATA_DIR / "build_summary.json").write_text(
        json.dumps(build_summary, indent=2), encoding="utf-8"
    )

    render_index(render_graph(), manifest)
    vault_note_pages = render_vault_note_pages(manifest, vault_notes)
    (DIST_DIR / "publication.json").write_text(
        json.dumps(
            {
                "published_at": manifest["generated_at"],
                "owner_revisions": {
                    note["id"][6:]: note["revision"]
                    for note in vault_notes
                    if note["id"].startswith("owner/")
                },
            }
        ),
        encoding="utf-8",
    )
    validate_snapshot(DIST_DIR, vault_notes)
    print(
        json.dumps(
            {
                "generated_at": manifest["generated_at"],
                "dist_dir": str(DIST_DIR),
                "site_data_dir": str(DATA_DIR),
                "pages": ["index.html"],
                "vault_notes": build_summary["vault_notes"],
                "rendered_session_note_count": build_summary["rendered_session_note_count"],
                "captured_session_count": build_summary["captured_session_count"],
                "graph_stats": build_summary["graph_stats"],
                "vault_note_pages": vault_note_pages,
            },
            indent=2,
        )
    )


def validate_snapshot(root: Path, notes: list[dict]) -> None:
    required = [
        root / relative
        for relative in (
            "index.html",
            "assets/site.css",
            "assets/reader-layout.css",
            "assets/app.js",
            "assets/graph.json",
            "assets/wiki-diagrams.js",
            "assets/wiki-diagram-frame.html",
            "assets/wiki-diagram-frame.js",
            "assets/vendor/mermaid-11.17.2.min.js",
            "publication.json",
        )
    ]
    required.extend(root / note["html"] for note in notes)
    if any(not path.is_file() or path.stat().st_size == 0 for path in required):
        raise RuntimeError("Wiki snapshot is missing a required artifact")
    for note in notes:
        page = (root / note["html"]).read_text(encoding="utf-8")
        marker = f'<meta name="mnemos-revision" content="{esc(note["revision"])}">'
        if (
            marker not in page
            or not page.startswith("<!doctype html>")
            or not page.rstrip().endswith("</html>")
        ):
            raise RuntimeError(
                f"Wiki snapshot page failed revision or HTML validation: {note['id']}"
            )
    graph = json.loads((root / "assets/graph.json").read_text(encoding="utf-8"))
    if (
        not isinstance(graph.get("nodes"), list)
        or not graph["nodes"]
        or not isinstance(graph.get("links"), list)
    ):
        raise RuntimeError("Wiki snapshot graph is invalid")


def main() -> None:
    global DIST_DIR
    live_root = DIST_DIR
    snapshots = live_root / ".snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    release = snapshots / (GENERATED_AT.strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(4))
    release.mkdir()
    DIST_DIR = release
    pointer = live_root / (".current-" + secrets.token_hex(4))
    previous = (live_root / "current").resolve() if (live_root / "current").is_symlink() else None
    try:
        build_snapshot()
        from workspaces import Workspaces

        redirects = dict(
            Workspaces(PROJECT_ROOT / "runtime").read().get("legacy_note_redirects", {})
        )
        if redirects:
            redirects.update(
                {
                    "projects/idea-inbox/index": "documents/project-portfolio",
                    "projects/blueprints/index": "documents/project-portfolio",
                    "documents/project-portfolio": "documents/project-portfolio",
                }
            )
        for old, target in redirects.items():
            if not re.fullmatch(
                r"projects/(?:idea-inbox/(?:archive/)?(?:IDEA-\d+|index)|blueprints/[\w-]+)", old
            ):
                if not re.fullmatch(
                    r"documents/(?:project-portfolio|mnemos-wiki-idea-inbox-workflow|vps1-services/idea-inbox/overview|wiki-guides/vps/vps1/services/idea-inbox/guides/[\w-]+)",
                    old,
                ):
                    continue
            if re.fullmatch(r"owner/[a-f0-9]{32}", target):
                url = "/?id=" + quote("owner:" + target[6:], safe="")
            elif target == "documents/project-portfolio":
                url = "/?space=horizon%2Fprojects"
            else:
                continue
            page = release / "vault" / (old + ".html")
            page.parent.mkdir(parents=True, exist_ok=True)
            if not page.exists():
                page.write_text(
                    f'<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={url}"><a href="{url}">Open the project in Mnemos Wiki</a>',
                    encoding="utf-8",
                )
        todo_redirect = release / "vault/documents/operator-todo-index.html"
        todo_redirect.parent.mkdir(parents=True, exist_ok=True)
        todo_redirect.write_text(
            '<!doctype html><meta charset="utf-8">'
            '<meta http-equiv="refresh" content="0;url=/?space=horizon%2Ftodo">'
            '<a href="/?space=horizon%2Ftodo">Open To Do in Mnemos Wiki</a>',
            encoding="utf-8",
        )
        pointer.symlink_to(release.relative_to(live_root), target_is_directory=True)
        os.replace(pointer, live_root / "current")
    except Exception:
        pointer.unlink(missing_ok=True)
        shutil.rmtree(release)
        raise
    finally:
        DIST_DIR = live_root
    # Keep the previous validated build for rollback. Rebuilds are serialized by the watcher.
    for candidate in snapshots.iterdir():
        if (
            candidate.is_dir()
            and not candidate.is_symlink()
            and candidate not in (release, previous)
        ):
            shutil.rmtree(candidate)


if __name__ == "__main__":
    main()
