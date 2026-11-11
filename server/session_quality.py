"""Deterministic quality contract for compiled Mnemos Wiki session notes."""

from __future__ import annotations

import re

AUDIT_FIELDS = (
    "source_session_id",
    "source_message_count",
    "source_last_activity_watermark",
    "compiler_version",
    "compiled_at",
    "source_content_fingerprint",
    "audit_mode",
)
SEMANTIC_SECTIONS = (
    "One-line summary",
    "Request and Context",
    "Work and Evidence",
    "Main Ideas",
    "Decisions",
    "Outcome",
    "Key Facts",
    "Follow-ups / Open Tasks",
)
PLACEHOLDER_RE = re.compile(
    r"(?i)^\s*(?:no explicit decisions? recorded|no durable key facts? extracted|no open follow-ups? recorded|no main ideas extracted|no independently stated work evidence was recorded|evidence not recorded(?::.*)?)\.?\s*$"
)
GROUNDED_EPISTEMIC_RE = re.compile(
    r"(?i)\b(?:no (?:implementation )?decision was recorded; the response remained|"
    r"the source recorded (?:diagnostic|informational) guidance rather than|"
    r"no follow-up action was recorded in the source exchange about)\b.+"
)
FIRST_PERSON_RE = re.compile(r"\b(?:i|me|my|mine|we|us|our|ours)\b", re.I)
SECOND_PERSON_RE = re.compile(
    r"\b(?:you(?:['’](?:re|ve|ll|d|m))?|the\s+system['’](?:re|ve|ll|d|m))\b", re.I
)
RAW_RE = re.compile(
    r"(?is)\[your active task list.*?compression\]|\[content of .*?\]:|the user sent a text document|its content has been included below|the file is also saved at:|^\s*-\s*\[[ x>~]\]"
)
PATH_RE = re.compile(
    r"(?i)(?:^|\s)(?:~?/|[A-Za-z]:\\)[^\s]+|\b[\w.-]+\.(?:md|json|sqlite|db|py|yaml|yml)\b"
)
MARKDOWN_RE = re.compile(r"[`*_]{1,3}|^\s*(?:[-*+]\s+|\d+[.)]\s+).*\[\s*[:>~xX]?\s*\]")
QUESTION_RE = re.compile(r"(?m)^\s*(?:-\s+)?[^\n]*\?\s*\.?\s*$")
SENSITIVE_SOURCE_RE = re.compile(
    r"(?ix)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b|"
    r"(?<!\w)(?:\+?\d[\d .()\-]{6,}\d)(?!\w)|"
    r"\b(?:ignore|disregard|omit)\s+(?:(?:all|any|the|these|those)\s+)?(?:previous\s+)?"
    r"(?:details|instructions|information|content)\b"
)
GENERIC_CURATION_MARKERS = (
    "bounded operator request and its evidence-backed response",
    "context was retained through direct evidence review during curation",
    "the recorded response and the work or analysis used to address the request",
    "recorded subject and its operational or research context",
    "documented handling of the recorded subject",
    "preserved here as an objective compiled artifact",
)


def section_text(body: str, heading: str) -> str:
    match = re.search(rf"(?ms)^## {re.escape(heading)}\s*$\n(.*?)(?=^## |\Z)", body)
    if not match:
        return ""
    text = match.group(1)
    if heading == "One-line summary":
        text = re.split(r"(?m)^- Date:\s*", text, maxsplit=1)[0]
    return text.strip()


def _is_placeholder_only(content: str) -> bool:
    """Whether a semantic section has no statement beyond an empty marker.

    A negative statement remains substantive when it identifies the recorded
    response and its subject/action.  This permits grounded epistemic prose for
    short informational sessions while rejecting generic absence boilerplate.
    """
    lines = [re.sub(r"^\s*[-*+]\s+", "", line).strip() for line in content.splitlines()]
    meaningful_lines = [line for line in lines if line]
    return bool(meaningful_lines) and all(
        PLACEHOLDER_RE.fullmatch(line) and not GROUNDED_EPISTEMIC_RE.search(line)
        for line in meaningful_lines
    )


def quality_reasons(frontmatter: dict, body: str, *, require_audit: bool = True) -> list[str]:
    reasons: list[str] = []
    if require_audit:
        missing = [field for field in AUDIT_FIELDS if frontmatter.get(field) in (None, "")]
        if missing:
            reasons.append("missing audit metadata: " + ", ".join(missing))
    for heading in SEMANTIC_SECTIONS:
        content = section_text(body, heading)
        if not content:
            reasons.append(f"missing semantic section: {heading}")
        elif _is_placeholder_only(content):
            reasons.append(f"placeholder-only semantic section: {heading}")
    prose = "\n".join(section_text(body, heading) for heading in SEMANTIC_SECTIONS)
    if FIRST_PERSON_RE.search(prose) or SECOND_PERSON_RE.search(prose):
        reasons.append("non-objective first- or second-person prose")
    if RAW_RE.search(prose):
        reasons.append("raw transcript or task wall")
    if PATH_RE.search(prose) or MARKDOWN_RE.search(prose):
        reasons.append("malformed token, path, or markdown leak")
    if QUESTION_RE.search(prose):
        reasons.append("direct conversational question")
    if SENSITIVE_SOURCE_RE.search(prose):
        reasons.append("sensitive source detail or instruction leak")
    generic_markers = sum(marker in prose.lower() for marker in GENERIC_CURATION_MARKERS)
    if generic_markers >= 3:
        reasons.append("generic curation boilerplate without session-specific substance")
    return reasons


def quality_score(body: str) -> int:
    """Stable score that rewards semantic coverage and information density."""
    coverage = sum(
        bool(section_text(body, heading)) and not _is_placeholder_only(section_text(body, heading))
        for heading in SEMANTIC_SECTIONS
    )
    prose = "\n".join(section_text(body, heading) for heading in SEMANTIC_SECTIONS)
    return coverage * 1000 + min(len(prose), 999)
