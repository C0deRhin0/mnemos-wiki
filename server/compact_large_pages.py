#!/usr/bin/env python3
"""Split oversized generated/mirrored vault notes without summarizing away source facts.

The parent becomes a compact navigational hub. Exact original Markdown is retained
verbatim across linked child pages, each kept below the normal lint threshold.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from wiki_common import parse_frontmatter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
CHILD_ROOT = VAULT_DIR / "_sections"
MAX_CHARS = 10_500
EXEMPT = {"documents/mnemos-wiki-complete-specification.md"}


def slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return value[:72] or "section"


def split_chunks(text: str) -> list[str]:
    """Keep paragraphs intact when possible; only split a single huge paragraph."""
    blocks = re.split(r"(?<=\n)\n", text)
    chunks: list[str] = []
    current = ""
    for block in blocks:
        if len(block) > MAX_CHARS:
            if current.strip():
                chunks.append(current.strip())
                current = ""
            chunks.extend(block[i : i + MAX_CHARS].strip() for i in range(0, len(block), MAX_CHARS))
            continue
        if current and len(current) + len(block) > MAX_CHARS:
            chunks.append(current.strip())
            current = block
        else:
            current += block
    if current.strip():
        chunks.append(current.strip())
    return chunks


def sections(body: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"(?m)^##\s+(.+?)\s*$", body))
    if not matches:
        return [("Reference", body.strip())]
    intro = body[: matches[0].start()].strip()
    result: list[tuple[str, str]] = []
    if intro:
        result.append(("Overview", intro))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        result.append((match.group(1).strip(), body[match.start() : end].strip()))
    return result


def frontmatter(title: str, parent_fm: dict, parent_rel: str) -> str:
    created = str(parent_fm.get("created") or "unknown")
    updated = str(parent_fm.get("updated") or created)
    note_type = str(parent_fm.get("type") or "document")
    tags = parent_fm.get("tags") or []
    sources = parent_fm.get("sources") or []
    confidence = str(parent_fm.get("confidence") or "medium")
    return "\n".join(
        [
            "---",
            f"title: {json.dumps(title, ensure_ascii=False)}",
            f"created: {created}",
            f"updated: {updated}",
            f"type: {note_type}",
            f"tags: {json.dumps(tags, ensure_ascii=False)}",
            f"sources: {json.dumps(sources, ensure_ascii=False)}",
            f"confidence: {confidence}",
            f"derived_from: {json.dumps(parent_rel)}",
            "---",
            "",
        ]
    )


def compact(path: Path) -> int:
    rel = path.relative_to(VAULT_DIR).as_posix()
    if rel.startswith(("_sections/", "owner/")) or rel in EXEMPT:
        return 0
    raw = path.read_text(encoding="utf-8", errors="replace")
    fm, body = parse_frontmatter(raw)
    if len(body) <= MAX_CHARS:
        return 0
    title = str(fm.get("title") or path.stem.replace("-", " ").title())
    target = CHILD_ROOT / path.with_suffix("").relative_to(VAULT_DIR)
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    children: list[tuple[str, str]] = []
    part = 0
    for heading, text in sections(body):
        for chunk_no, chunk in enumerate(split_chunks(text), start=1):
            part += 1
            suffix = "" if chunk_no == 1 else f" (part {chunk_no})"
            child_title = f"{title} — {heading}{suffix}"
            child_rel = (
                (target / f"{part:02d}-{slug(heading)}-{chunk_no}.md")
                .relative_to(VAULT_DIR)
                .with_suffix("")
                .as_posix()
            )
            child_body = f"# {child_title}\n\n> Exact source-grounded section from [[{rel[:-3]}]].\n\n{chunk}\n\n## Linked Context\n\n- [[{rel[:-3]}]]\n"
            (target / f"{part:02d}-{slug(heading)}-{chunk_no}.md").write_text(
                frontmatter(child_title, fm, rel) + child_body, encoding="utf-8"
            )
            children.append((heading + suffix, child_rel))
    hub = [
        f"# {title}",
        "",
        "> **Compact navigation hub.** The canonical source-grounded content is preserved verbatim in the linked sections below.",
        "",
        "## Sections",
        "",
    ]
    hub.extend(f"- [[{child_rel}|{label}]]" for label, child_rel in children)
    hub.extend(["", "## Linked Context", "", "- [[index]]"])
    path.write_text(frontmatter(title, fm, rel) + "\n".join(hub) + "\n", encoding="utf-8")
    return len(children)


def retain_cron_archive_hubs() -> int:
    """Keep old section URLs navigable after raw cron output ages out."""
    retained = 0
    for directory in sorted((CHILD_ROOT / "cron-archives").glob("*")):
        if (
            directory.is_symlink()
            or not directory.is_dir()
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", directory.name)
        ):
            continue
        relative = f"cron-archives/{directory.name}.md"
        parent = VAULT_DIR / relative
        if parent.exists() or parent.is_symlink():
            continue
        children = []
        for child in sorted(directory.glob("*.md")):
            if child.is_symlink() or not child.is_file():
                continue
            metadata, _ = parse_frontmatter(child.read_text(encoding="utf-8"))
            if metadata.get("derived_from") == relative:
                children.append((child.relative_to(VAULT_DIR).with_suffix("").as_posix(), metadata))
        if not children:
            continue
        title = f"Cron Run Archive - {directory.name}"
        metadata = {
            **children[0][1],
            "type": "cron-archive",
            "sources": [ident + ".md" for ident, _ in children],
        }
        body = [
            f"# {title}",
            "",
            "Original daily output is no longer present in the current cron source. "
            "These retained sections preserve the previously published archive.",
            "",
            "## Retained sections",
            "",
            *(f"- [[{ident}|{child['title']}]]" for ident, child in children),
            "",
        ]
        parent.parent.mkdir(parents=True, exist_ok=True)
        parent.write_text(
            frontmatter(title, metadata, relative) + "\n".join(body), encoding="utf-8"
        )
        retained += 1
    return retained


def main() -> None:
    print(f"retained_cron_archive_hubs={retain_cron_archive_hubs()}")


if __name__ == "__main__":
    main()
