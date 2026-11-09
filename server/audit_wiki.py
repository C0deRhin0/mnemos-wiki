#!/usr/bin/env python3
"""Produce a repeatable, all-vault content-quality inventory."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from lint_wiki import lint
from wiki_common import iter_vault_markdown, load_note, parse_frontmatter

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
SITE_DATA = PROJECT_ROOT / "site-data"


def audit() -> dict:
    notes = [load_note(path, VAULT_DIR) for path in iter_vault_markdown(VAULT_DIR)]
    lint_report = lint()
    issues_by_path: dict[str, list[str]] = {}
    for issue in lint_report["issues"]:
        issues_by_path.setdefault(issue["path"], []).append(issue["code"])
    audited_notes = []
    for note in notes:
        frontmatter, _ = parse_frontmatter(
            (VAULT_DIR / note.path).read_text(encoding="utf-8", errors="replace")
        )
        audited_notes.append(
            {
                "path": note.path,
                "type": note.type,
                "summary_chars": len(note.summary),
                "quality_severity": frontmatter.get("quality_severity") or "acceptable",
                "issues": issues_by_path.get(note.path, []),
            }
        )
    remediation = [
        note["path"] for note in audited_notes if note["quality_severity"] == "needs-review"
    ]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "notes_audited": len(notes),
        "by_type": dict(sorted(Counter(note.type for note in notes).items())),
        "lint_issue_count": lint_report["issue_count"],
        "notes_needing_human_quality_remediation": remediation,
        "notes": audited_notes,
    }


def write_report(report: dict) -> None:
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    (SITE_DATA / "wiki-content-audit.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    lines = [
        "# Wiki Content Quality Audit",
        "",
        f"Generated: {report['generated_at']}",
        f"Notes audited: {report['notes_audited']}",
        "",
        "## Notes by type",
    ]
    lines.extend(f"- `{note_type}`: {count}" for note_type, count in report["by_type"].items())
    lines.extend(["", "## Note inventory"])
    if report["notes_needing_human_quality_remediation"]:
        lines.extend(["", "## Notes needing human-quality remediation"])
        lines.extend(f"- `{path}`" for path in report["notes_needing_human_quality_remediation"])
    lines.extend(
        f"- `{note['path']}` ({note['type']}): {', '.join(note['issues']) or 'no lint findings'}"
        for note in report["notes"]
    )
    (SITE_DATA / "wiki-content-audit.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-report", action="store_true")
    args = parser.parse_args()
    report = audit()
    if args.write_report:
        write_report(report)
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
