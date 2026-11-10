#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from wiki_common import SECRET_PATTERNS, iter_vault_markdown, load_note, parse_frontmatter
from session_quality import AUDIT_FIELDS, quality_reasons

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
SITE_DATA = PROJECT_ROOT / "site-data"
DB_PATH = SITE_DATA / "wiki-search.sqlite"
MAX_SAFE_PAGE_CHARS = 12000
LARGE_PAGE_EXEMPTIONS = {"documents/mnemos-wiki-complete-specification.md"}
SEVERITY_ORDER = {"low": 1, "medium": 2, "high": 3, "critical": 4}
SESSION_SECTIONS = (
    "One-line summary",
    "Request and Context",
    "Work and Evidence",
    "Main Ideas",
    "Decisions",
    "Outcome",
    "Key Facts",
    "Follow-ups / Open Tasks",
    "Linked Context",
)
FIRST_PERSON_RE = re.compile(r"\b(?:i|me|my|mine|we|us|our|ours)\b", re.I)
RAW_SESSION_ARTIFACT_RE = re.compile(
    r"(?is)\[your active task list.*?compression\]|\[content of .*?\]:|the user sent a text document|its content has been included below|the file is also saved at:|^\s*-\s*\[[ x>~]\]"
)
SESSION_PATH_FRAGMENT_RE = re.compile(
    r"(?i)(?:^|\s)(?:~?/|[A-Za-z]:\\)[^\s]+|\b[\w.-]+\.(?:md|json|sqlite|db|py|yaml|yml)\b"
)
SESSION_MARKDOWN_LEAK_RE = re.compile(r"[`*_]{1,3}|^\s*(?:[-*+]\s+|\d+[.)]\s+).*\[\s*[:>~xX]?\s*\]")
SESSION_DIRECT_QUESTION_RE = re.compile(r"(?m)^\s*(?:-\s+)?[^\n]*\?\s*\.?\s*$")
SESSION_UNOBJECTIVE_PROSE_RE = re.compile(
    r"\b(?:you(?:['’](?:re|ve|ll|d|m))?|the\s+system['’](?:re|ve|ll|d|m))\b", re.I
)
EVIDENCE_NOT_RECORDED = "Evidence not recorded: no intelligible objective claim could be safely compiled from available evidence."


def _issue(severity: str, code: str, path: str, message: str) -> dict:
    return {"severity": severity, "code": code, "path": path, "message": message}


def _session_prose(body: str) -> str:
    sections = []
    for heading in SESSION_SECTIONS[:-1]:
        match = re.search(rf"(?ms)^## {re.escape(heading)}\s*$\n(.*?)(?=^## |\Z)", body)
        if match:
            section = match.group(1)
            if heading == "One-line summary":
                # The renderer keeps session metadata below the summary in the
                # same Markdown section. It is structural metadata, not prose
                # subject to the compiled-prose quality rules.
                section = re.split(r"(?m)^- Date:\s*", section, maxsplit=1)[0]
            sections.append(section)
    return "\n".join(sections)


def schema_tags() -> set[str]:
    path = VAULT_DIR / "SCHEMA.md"
    if not path.exists():
        return set()
    text = path.read_text(encoding="utf-8", errors="replace")
    tags: set[str] = set()
    in_taxonomy = False
    for line in text.splitlines():
        if line.startswith("## Tag Taxonomy"):
            in_taxonomy = True
            continue
        if in_taxonomy and line.startswith("## "):
            break
        if in_taxonomy:
            tags.update(part.strip() for part in __import__("re").findall(r"`([^`]+)`", line))
    return tags


def lint() -> dict:
    issues = []
    notes = [load_note(p, VAULT_DIR) for p in iter_vault_markdown(VAULT_DIR)]
    ids = {n.id for n in notes}
    from workspaces import Workspaces

    redirects = dict(
        Workspaces(VAULT_DIR.parent / "runtime").read().get("legacy_note_redirects", {})
    )
    if redirects:
        redirects = {
            key: ("index" if target == "documents/project-portfolio" else target)
            for key, target in redirects.items()
        }
        redirects.update(
            {
                "projects/idea-inbox/index": "index",
                "projects/blueprints/index": "index",
                "documents/project-portfolio": "index",
            }
        )
    linked = set()
    allowed_tags = schema_tags()
    for note in notes:
        if any(pattern.search(note.body) for pattern in SECRET_PATTERNS):
            issues.append(
                _issue(
                    "critical",
                    "privacy-secret-pattern",
                    note.path,
                    "probable secret or private identifier pattern found",
                )
            )
        for field in ["title", "created", "updated", "type", "tags", "sources", "confidence"]:
            fm, _ = parse_frontmatter(
                (VAULT_DIR / note.path).read_text(encoding="utf-8", errors="replace")
            )
            if field not in fm and note.path != "index.md":
                issues.append(
                    _issue(
                        "high",
                        "missing-frontmatter",
                        note.path,
                        f"missing frontmatter field: {field}",
                    )
                )
        for original_link in note.links:
            link = redirects.get(original_link, original_link)
            if link not in ids:
                issues.append(
                    _issue("high", "broken-wikilink", note.path, f"broken wikilink: {link}")
                )
            else:
                linked.add(link)
        if allowed_tags:
            for tag in note.tags:
                if tag not in allowed_tags:
                    issues.append(
                        _issue(
                            "low",
                            "unknown-tag",
                            note.path,
                            f"tag not listed in schema taxonomy: {tag}",
                        )
                    )
        if not note.summary or note.summary == note.title or len(note.summary) < 24:
            issues.append(_issue("medium", "weak-summary", note.path, "missing or weak summary"))
        if note.size_chars > MAX_SAFE_PAGE_CHARS and note.path not in LARGE_PAGE_EXEMPTIONS:
            issues.append(
                _issue("low", "large-page", note.path, f"page over {MAX_SAFE_PAGE_CHARS} chars")
            )
        if note.confidence == "low":
            issues.append(_issue("medium", "low-confidence", note.path, "page has low confidence"))
        text = (VAULT_DIR / note.path).read_text(encoding="utf-8", errors="replace")
        if note.type == "session":
            body = note.body
            frontmatter, _ = parse_frontmatter(text)
            prose = _session_prose(body)
            manual_value = frontmatter.get("manual_quality_override")
            manual_override = manual_value is True or str(manual_value).strip().lower() == "true"
            contract_reasons = quality_reasons(frontmatter, body, require_audit=not manual_override)
            missing_audit = [
                field for field in AUDIT_FIELDS if frontmatter.get(field) in (None, "")
            ]
            if missing_audit and not manual_override:
                issues.append(
                    _issue(
                        "high",
                        "session-missing-audit-metadata",
                        note.path,
                        "automatic session note is missing: " + ", ".join(missing_audit),
                    )
                )
            # Manual curation bypasses automatic-source audit fields only. Its
            # published prose still has to satisfy the shared quality contract.
            if contract_reasons:
                severity = (
                    "high"
                    if str(frontmatter.get("quality_severity") or "") == "acceptable"
                    else "medium"
                )
                issues.append(
                    _issue(
                        severity,
                        "session-quality-contract-failed",
                        note.path,
                        "; ".join(contract_reasons),
                    )
                )
            if FIRST_PERSON_RE.search(body):
                issues.append(
                    _issue(
                        "high",
                        "session-first-person",
                        note.path,
                        "session note uses first-person or conversational narration",
                    )
                )
            for heading in SESSION_SECTIONS:
                if f"## {heading}" not in body:
                    issues.append(
                        _issue(
                            "high",
                            "session-missing-section",
                            note.path,
                            f"missing required session section: {heading}",
                        )
                    )
            if not re.search(r"## Request and Context\s+[-*]\s+.{24,}", body, re.S):
                issues.append(
                    _issue(
                        "medium",
                        "session-weak-context",
                        note.path,
                        "request/context is missing or too weak to orient a reader",
                    )
                )
            if RAW_SESSION_ARTIFACT_RE.search(body):
                issues.append(
                    _issue(
                        "high",
                        "session-raw-artifact",
                        note.path,
                        "session note contains a raw task-list, prompt, or transcript artifact",
                    )
                )
            malformed = (
                SESSION_PATH_FRAGMENT_RE.search(prose)
                or SESSION_MARKDOWN_LEAK_RE.search(prose)
                or SESSION_UNOBJECTIVE_PROSE_RE.search(prose)
            )
            if malformed:
                issues.append(
                    _issue(
                        "high",
                        "session-malformed-prose",
                        note.path,
                        "session prose contains a path, formatting leak, task-list fragment, or non-objective second-person phrasing",
                    )
                )
            if SESSION_DIRECT_QUESTION_RE.search(prose):
                issues.append(
                    _issue(
                        "high",
                        "session-direct-question",
                        note.path,
                        "session prose contains a direct conversational question",
                    )
                )
            contains_marker = EVIDENCE_NOT_RECORDED in prose
            reported_quality = str(frontmatter.get("quality_severity") or "")
            # A contract failure is a visible deferred-review state, including
            # for manually curated notes with generic or non-substantive prose.
            needs_review = bool(
                contract_reasons
                or malformed
                or SESSION_DIRECT_QUESTION_RE.search(prose)
                or contains_marker
            )
            if needs_review:
                issues.append(
                    _issue(
                        "medium",
                        "session-needs-human-review",
                        note.path,
                        "session evidence could not be fully compiled into objective prose and needs human-quality remediation",
                    )
                )
            if reported_quality != ("needs-review" if needs_review else "acceptable"):
                issues.append(
                    _issue(
                        "high",
                        "session-quality-severity-mismatch",
                        note.path,
                        "quality_severity does not reflect the note’s compiled-prose quality",
                    )
                )
        if "contested: true" in text or "contradictions:" in text:
            issues.append(
                _issue("medium", "contested", note.path, "page marked contested or contradictory")
            )
    for note in notes:
        if note.id != "index" and note.id not in linked and not note.links:
            issues.append(
                _issue("medium", "orphan-page", note.path, "page has no inlinks or outlinks")
            )
    if DB_PATH.exists():
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        db_rows = {
            r["id"]: r for r in conn.execute("SELECT id,path,content_hash FROM notes").fetchall()
        }
        conn.close()
        for note in notes:
            if note.privacy == "sensitive-review":
                continue
            if note.id not in db_rows:
                issues.append(
                    _issue(
                        "high", "search-index-drift", note.path, "note exists but is not indexed"
                    )
                )
            elif db_rows[note.id]["content_hash"] != note.content_hash:
                issues.append(
                    _issue("high", "search-index-drift", note.path, "indexed content hash is stale")
                )
        for nid, row in db_rows.items():
            if nid not in ids:
                issues.append(
                    _issue(
                        "high", "search-index-drift", row["path"], "indexed note no longer exists"
                    )
                )
    counts = Counter(i["severity"] for i in issues)
    remediation_paths = sorted(
        {issue["path"] for issue in issues if issue["code"] == "session-needs-human-review"}
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "issue_count": len(issues),
        "counts": dict(counts),
        "needs_human_quality_remediation": remediation_paths,
        "issues": issues,
    }


def write_reports(report: dict) -> None:
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    (SITE_DATA / "wiki-lint-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    lines = [
        "# Wiki Lint Report",
        "",
        f"Generated: {report['generated_at']}",
        "",
        f"Issues: {report['issue_count']}",
        "",
    ]
    for issue in report["issues"]:
        lines.append(
            f"- **{issue['severity']}** `{issue['code']}` {issue['path']}: {issue['message']}"
        )
    (SITE_DATA / "wiki-lint-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--write-report", action="store_true")
    parser.add_argument("--fail-on", choices=SEVERITY_ORDER, default=None)
    args = parser.parse_args()
    report = lint()
    if args.write_report:
        write_reports(report)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if args.fail_on and any(
        SEVERITY_ORDER[i["severity"]] >= SEVERITY_ORDER[args.fail_on] for i in report["issues"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
