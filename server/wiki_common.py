#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import re
from zoneinfo import ZoneInfo

PHT_TZ = ZoneInfo("Asia/Manila")

FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----.*?-----END [A-Z ]+ PRIVATE KEY-----", re.S),
    # Avoid prose such as “bearer authentication”; real bearer tokens normally contain a digit or token delimiter.
    re.compile(
        r"Bearer\s+(?=[A-Za-z0-9._-]{12,}\b)(?=[A-Za-z0-9._-]*[0-9._-])[A-Za-z0-9._-]+", re.I
    ),
    re.compile(r"\bsk-[A-Za-z0-9]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{12,}\b"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_\-.]+\.[A-Za-z0-9_\-.]+"),
    re.compile(r'(?i)\b(chat_id|user_id)["\']?\s*[:=]\s*["\']?\d{6,}'),
]


@dataclass(frozen=True)
class WikiNote:
    id: str
    path: str
    title: str
    type: str
    tags: list[str]
    sources: list[str]
    source_profile: str
    source_agent_role: str
    confidence: str
    privacy: str
    updated: str
    body: str
    summary: str
    key_facts: list[str]
    links: list[str]
    size_chars: int
    content_hash: str


def parse_scalar_or_json(value: str):
    value = value.strip()
    if not value:
        return ""
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        return value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            inner = value[1:-1].strip()
            if not inner:
                return []
            return [part.strip().strip("\"'") for part in inner.split(",") if part.strip()]
    if value.lower() == "true":
        return True
    if value.lower() == "false":
        return False
    return value


def parse_frontmatter(text: str) -> tuple[dict, str]:
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    fm: dict[str, object] = {}
    list_key: str | None = None
    for line in match.group(1).splitlines():
        stripped_line = line.lstrip()
        if stripped_line.startswith("- ") and list_key:
            fm.setdefault(list_key, []).append(parse_scalar_or_json(stripped_line[2:].strip()))
            continue
        list_key = None
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if not value:
            fm[key] = []
            list_key = key
            continue
        fm[key] = parse_scalar_or_json(value)
    return fm, text[match.end() :].lstrip("\n")


def normalize_tags(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = parse_scalar_or_json(value)
        if isinstance(value, str):
            return [t.strip() for t in value.split(",") if t.strip()]
    if isinstance(value, (list, tuple)):
        return [str(t).strip().strip("\"'") for t in value if str(t).strip()]
    return [str(value).strip()]


def normalize_list(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        parsed = parse_scalar_or_json(value)
        if parsed is value or isinstance(parsed, str):
            return [value] if value else []
        value = parsed
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value)]


def note_id_from_path(path: Path, vault_dir: Path) -> str:
    return path.relative_to(vault_dir).as_posix().removesuffix(".md")


def format_pht_label(dt: datetime) -> str:
    return dt.astimezone(PHT_TZ).strftime("%Y-%m-%d %H:%M:%S") + " PHT"


WIKILINK_RE = re.compile(r"\[\[([^\[\]\r\n|]+)(?:\|([^\[\]\r\n]+))?\]\]")


def wikilink_rule(href):
    """Render wikilinks only where Markdown permits inline markup."""

    def parse(state, silent: bool) -> bool:
        if state.linkLevel or not state.src.startswith("[[", state.pos):
            return False
        match = WIKILINK_RE.match(state.src, state.pos, state.posMax)
        if not match or not match[1].strip():
            return False
        target = match[1].strip()
        if not silent:
            start = state.push("link_open", "a", 1)
            start.meta["wiki_target"] = target
            start.attrSet("href", href(target))
            state.push("text", "", 0).content = (match[2] or target).strip()
            state.push("link_close", "a", -1)
        state.pos = match.end()
        return True

    return parse


@lru_cache(maxsize=1)
def _wikilink_parser():
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark").enable("table")
    parser.inline.ruler.before("link", "wiki_link", wikilink_rule(lambda target: target))
    return parser


def extract_wikilinks(markdown: str) -> list[str]:
    """Return referenced note IDs; the inline rule retains fragments for rendering."""
    targets = {}
    for token in _wikilink_parser().parse(markdown):
        for child in token.children or ():
            target = child.meta.get("wiki_target", "").partition("#")[0].removesuffix(".md")
            if target:
                targets[target] = None
    return list(targets)


def _clean_inline(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m.group(2) or m.group(1), text)
    text = re.sub(r"\[[^\]]+\]\([^)]+\)", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" #-*\t")
    return text


def extract_summary(body: str, frontmatter: dict, limit: int = 360) -> str:
    if frontmatter.get("summary"):
        return _clean_inline(str(frontmatter["summary"]))[:limit]
    lines = body.splitlines()
    title = str(frontmatter.get("title") or "")
    for i, line in enumerate(lines):
        if re.match(r"##\s+(One-line summary|Summary)\s*$", line.strip(), re.I):
            for candidate in lines[i + 1 : i + 8]:
                cleaned = _clean_inline(candidate)
                if cleaned and not cleaned.startswith("#"):
                    return cleaned[:limit]
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped == "---":
            continue
        cleaned = _clean_inline(stripped)
        if cleaned:
            return cleaned[:limit]
    return title or "Untitled"


def extract_key_facts(body: str, limit: int = 5) -> list[str]:
    sections: dict[str, list[str]] = {}
    current = ""
    for line in body.splitlines():
        heading = re.match(r"^##\s+(.+?)\s*$", line.strip())
        if heading:
            current = heading.group(1).strip().lower()
            sections.setdefault(current, [])
            continue
        if current:
            sections.setdefault(current, []).append(line)

    facts: list[str] = []
    preferred_sections = [
        "decisions",
        "key facts",
        "outcome",
        "follow-ups / open tasks",
        "followups / open tasks",
    ]
    for section in preferred_sections:
        for line in sections.get(section, []):
            cleaned = _clean_inline(line)
            if cleaned and line.lstrip().startswith("- ") and not cleaned.lower().startswith("no "):
                facts.append(cleaned)
            if len(facts) >= limit:
                return facts
    if facts:
        return facts

    metadata_prefixes = (
        "date:",
        "time:",
        "session ref:",
        "source:",
        "messages:",
        "tool calls:",
        "status:",
    )
    for line in body.splitlines():
        cleaned = _clean_inline(line)
        if not cleaned or cleaned.lower().startswith(metadata_prefixes):
            continue
        if line.lstrip().startswith("- ") or re.search(
            r"\b(decision|fact|current direction|recommendation):", cleaned, re.I
        ):
            facts.append(cleaned)
        if len(facts) >= limit:
            break
    return facts


def classify_privacy(path: str, frontmatter: dict, body: str) -> str:
    if str(frontmatter.get("privacy") or ""):
        return str(frontmatter["privacy"])
    if path.startswith(("raw/", "sources/")):
        return "raw-source"
    if any(pattern.search(body) for pattern in SECRET_PATTERNS):
        return "sensitive-review"
    return "safe-summary"


def infer_type(rel_path: str, frontmatter: dict) -> str:
    if frontmatter.get("type"):
        return str(frontmatter["type"]).strip('"')
    top = rel_path.split("/", 1)[0]
    return {
        "documents": "document",
        "sessions": "session",
        "decisions": "decision",
        "entities": "entity",
        "queries": "query",
    }.get(top, top.rstrip("s") or "note")


def load_note(path: Path, vault_dir: Path) -> WikiNote:
    from wiki_effective import read_effective_markdown

    text = read_effective_markdown(path, vault_dir)
    fm, body = parse_frontmatter(text)
    rel = path.relative_to(vault_dir).as_posix()
    title = str(
        fm.get("title")
        or next(
            (l[2:].strip() for l in body.splitlines() if l.startswith("# ")),
            path.stem.replace("-", " ").title(),
        )
    )
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return WikiNote(
        id=note_id_from_path(path, vault_dir),
        path=rel,
        title=title,
        type=infer_type(rel, fm),
        tags=normalize_tags(fm.get("tags")),
        sources=normalize_list(fm.get("sources")),
        source_profile=str(fm.get("source_profile") or "default"),
        source_agent_role=str(fm.get("source_agent_role") or "orchestrator"),
        confidence=str(fm.get("confidence") or "medium"),
        privacy=classify_privacy(rel, fm, body),
        updated=str(fm.get("updated") or fm.get("created") or ""),
        body=body,
        summary=extract_summary(body, fm),
        key_facts=extract_key_facts(body),
        links=extract_wikilinks(body),
        size_chars=len(text),
        content_hash=content_hash,
    )


def iter_vault_markdown(vault_dir: Path):
    # Owner overlays remain discoverable if regeneration retires their source.
    from generated_review import GeneratedReviews
    from wiki_effective import read_effective_markdown
    from workspaces import Workspaces
    from space_tree import note_in_trash

    paths = {
        path
        for path in vault_dir.rglob("*.md")
        if path.name != "SCHEMA.md"
        and not path.relative_to(vault_dir).as_posix().startswith("_meta/")
    }
    for record in GeneratedReviews(vault_dir.parent / "runtime" / "editor-overlays").records():
        ident = record["document_id"]
        if not ident.startswith("generated:"):
            raise ValueError("invalid overlay identifier")
        name = ident[len("generated:") :]
        rel = Path(name)
        if (
            not name
            or not rel.parts
            or rel.is_absolute()
            or any(part in (".", "..") for part in rel.parts)
            or rel.parts[0] in ("owner", "_meta")
        ):
            raise ValueError("invalid overlay identifier")
        path = vault_dir / (name + ".md")
        read_effective_markdown(path, vault_dir)
        paths.add(path)
    organization = Workspaces(vault_dir.parent / "runtime")
    state = organization.read()
    if not state.get("space_trash"):
        yield from sorted(paths)
        return
    tree = organization.catalog(state)
    yield from (
        path
        for path in sorted(paths)
        if not note_in_trash(path.relative_to(vault_dir).with_suffix("").as_posix(), tree)
    )
