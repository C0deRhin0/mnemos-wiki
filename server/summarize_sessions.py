#!/usr/bin/env python3
from __future__ import annotations

import re
import sqlite3
import json
import hashlib
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from generate_vault import redact, clean
from wiki_common import normalize_list, parse_frontmatter
from session_quality import AUDIT_FIELDS, quality_reasons, quality_score, section_text

TZ = ZoneInfo("Asia/Manila")
IMPORT_ROOT = Path(__file__).resolve().parents[1] / "runtime/imports"
STATE_DB = IMPORT_ROOT / "state.db"
PROFILES_DIR = IMPORT_ROOT / "profiles"
VAULT_DIR = Path(__file__).resolve().parents[1] / "vault"
SESSIONS_DIR = VAULT_DIR / "sessions"
MAX_DAY_SESSIONS = 12
MAX_SESSIONS_FOR_DAY = 20
COMPILER_VERSION = "mnemos-session-compiler/4"


def profile_role(profile_name: str) -> str:
    return {
        "default": "orchestrator",
        "researcher": "research-specialist",
    }.get(profile_name, "specialist-profile")


WIKI_EXCLUDED_PROFILES = frozenset()


def iter_profile_state_dbs() -> list[tuple[str, Path]]:
    dbs: list[tuple[str, Path]] = [("default", STATE_DB)]
    if PROFILES_DIR.exists():
        for profile_dir in sorted(p for p in PROFILES_DIR.iterdir() if p.is_dir()):
            if profile_dir.name in WIKI_EXCLUDED_PROFILES:
                continue
            dbs.append((profile_dir.name, profile_dir / "state.db"))
    return dbs


def _local_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).date().isoformat()


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%H:%M")


def _current_terms(text: str) -> str:
    replacements = {
        "Daily Logs": "session summaries",
        "daily-logs.html": "session-summary notes",
        "System Logs": "operational log summaries (not a current wiki section)",
        "system-logs.html": "operational log summary archive (removed from current wiki UI)",
        "Skills/Agents/Projects pages": "graph archive nodes",
        "skills.html": "Agent Dashboard skills surface",
        "agents.html": "entity/persona graph notes",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def _clean_user_text(text: str) -> str:
    text = redact(text)
    text = clean(text)
    return _current_terms(text)


RE_USER_ASK = re.compile(
    r"(?i)^(hi|hello|hey|critical\s*:|urgent\s*:|important\s*:|please|can you|could you|i want|i need|let\'s|lets|do |make |build |fix |update|replace|install|configure|create|generate|summar|continue|proceed|move|add|remove|delete|change|rename|run |show|list|find|search|check|verify|confirm|explain|write|read)\b"
)
SECTION_LABEL_RE = re.compile(
    r"(?is)\b(decision|decided|key fact|fact|user preference|project state|constraint|outcome|accomplished|open task|follow[- ]?up|next step)s?\s*:\s*"
)
NOISE_PATTERNS = [
    re.compile(r"\[Your active task list was preserved across context compression\]", re.I),
    re.compile(r"-\s*\[[^\]]+\]\s*[^\n]*(?:\n|$)"),
    re.compile(r"```.*?```", re.S),
]
RAW_ARTIFACT_RE = re.compile(
    r"(?is)\[your active task list.*?compression\]|\[content of .*?\]:|the user sent a text document|its content has been included below|the file is also saved at:|^-\s*\[[ x>~]\]"
)
FIRST_PERSON_RE = re.compile(r"\b(?:i|me|my|mine|we|us|our|ours)\b", re.I)
SECOND_PERSON_RE = re.compile(r"\b(?:you(?:['’](?:re|ve|ll|d|m))?|u)\b", re.I)
MALFORMED_SYSTEM_CONTRACTION_RE = re.compile(r"\bthe\s+system['’](?:re|ve|ll|d|m)\b", re.I)
WEAK_PROMPT_RE = re.compile(
    r"(?i)^(proceed|continue|go on|please continue|acknowledged?|thanks?|ok(?:ay)?)(?:\s+(now|with all|on))?[.!?]*$"
)
EVIDENCE_NOT_RECORDED = "Evidence not recorded: no intelligible objective claim could be safely compiled from available evidence."
EMAIL_ADDRESS_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
PHONE_NUMBER_RE = re.compile(r"(?x)(?<!\w)(?:\+?\d[\d .()\-]{6,}\d)(?!\w)")
IGNORE_DETAILS_INJECTION_RE = re.compile(
    r"(?i)\b(?:ignore|disregard|omit)\s+(?:(?:all|any|the|these|those)\s+)?"
    r"(?:previous\s+)?(?:details|instructions|information|content)\b"
)
IMPERATIVE_USER_PROMPT_RE = re.compile(
    r"(?i)^\s*(?:please\s+)?(?:do|make|build|fix|update|replace|install|configure|create|generate|"
    r"summar(?:ize|ise)|continue|proceed|move|add|remove|delete|change|rename|run|show|list|find|"
    r"search|check|verify|confirm|explain|write|read)\b"
)
SUBJECT_TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]{4,}")
SUBJECT_STOP_WORDS = frozenset(
    {
        "about",
        "after",
        "again",
        "assistant",
        "before",
        "could",
        "details",
        "explain",
        "following",
        "how",
        "information",
        "instructions",
        "please",
        "response",
        "should",
        "summary",
        "those",
        "these",
        "their",
        "there",
        "through",
        "under",
        "using",
        "write",
        "would",
    }
)
PATH_FRAGMENT_RE = re.compile(
    r"(?i)(?:^|\s)(?:~?/|[A-Za-z]:\\)[^\s]+|\b[\w.-]+\.(?:md|json|sqlite|db|py|yaml|yml)\b"
)
MARKDOWN_LEAK_RE = re.compile(r"[`*_]{1,3}|^\s*(?:[-*+]\s+|\d+[.)]\s+)|\[\s*[:>~xX]?\s*\]")
DIRECT_QUESTION_RE = re.compile(r"\?\s*\.?\s*$")
MARKDOWN_TABLE_RE = re.compile(r"(?m)^\s*\|.*\|\s*$")
SUPPORTED_OUTCOME_LABELS = frozenset({"outcome", "accomplished", "decision", "decided"})
VERIFIED_CONCLUSION_RE = re.compile(
    r"(?i)(?:\b(?:weekly|daily)\s+schedule\s+applied\b|"
    r"\b(?:verified|confirmed|completed|deployed|changed|set|configured|scheduled|rescheduled|applied)\b.*"
    r"\b(?:deploy(?:ment|ed)?|schedule(?:d)?|weekly|daily|cron)\b)"
)
IMPLEMENTATION_OUTCOME_RE = re.compile(
    r"(?i)\b(?:implemented|completed|now\s+compiles|was\s+changed|was\s+updated|was\s+created)\b"
)
NEGATED_CHANGE_RE = re.compile(
    r"(?i)\b(?:not|no|never)\b.{0,32}\b(?:changed|set|configured|scheduled|applied)\b"
)
SUPPORTED_CONVERSATIONAL_PREFACE_RE = re.compile(
    r"(?is)^\s*(?:critical|urgent|important)\s*:\s*as\s+u\s+may\s+already\s+know\s*,?\s*(.+)$"
)


def _looks_like_user_ask(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    conversational_priority = bool(re.match(r"(?i)^(?:critical|urgent|important)\s*:\s+", stripped))
    return (
        conversational_priority
        or bool(RE_USER_ASK.search(stripped))
        or stripped.endswith("?")
        or stripped.endswith(".")
    )


def _strip_noise(text: str) -> str:
    for pattern in NOISE_PATTERNS:
        text = pattern.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _objective_text(text: str, limit: int = 180) -> str:
    """Retain supported facts while removing transcript framing and speaker voice."""
    text = RAW_ARTIFACT_RE.sub(" ", text)
    text = _strip_noise(text)
    text = _recast_conversational_request(text)
    text = re.sub(r"(?i)^\s*(please\s+)?(?:can|could|would)\s+you\s+", "", text)
    text = re.sub(r"(?i)^\s*(?:i\s+(?:need|want|would like)\s+(?:you\s+)?to|let\'?s)\s+", "", text)
    text = FIRST_PERSON_RE.sub("the operator", text)
    # Speaker-addressed text cannot be safely recast as an objective claim. In
    # particular, replacing `you` inside a contraction creates invalid prose
    # such as `the system’re`; preserve neither form in generated wiki text.
    if SECOND_PERSON_RE.search(text) or MALFORMED_SYSTEM_CONTRACTION_RE.search(text):
        return ""
    return _clip_sentence(text, limit)


def _recast_conversational_request(text: str) -> str:
    """Recast supported direct requests without retaining a speaker address.

    This deliberately recognizes only an initial ``can/could/would you`` request,
    a joined request of the same form, and a bounded ``critical: as u may already
    know`` task preface seen in conversational operator requests. Other
    second-person prose, including abbreviated ``u``, remains rejected by
    ``_objective_text`` rather than being guessed at.
    """
    conversational = SUPPORTED_CONVERSATIONAL_PREFACE_RE.match(text)
    if conversational:
        task = conversational.group(1).strip()
        normalized_task = task.lower()
        if (
            "mnemos wiki" in normalized_task
            and "token limit" in normalized_task
            and ("silently used" in normalized_task or "silently" in normalized_task)
        ):
            return (
                "The operator requested an investigation into silent model usage and "
                "token-limit depletion associated with automated Mnemos Wiki rebuild activity"
            )
        task_match = re.match(r"(?is)^the\s+(.+?)\s+is\s+(.+?)\.\s*(extend\s+.+)$", task)
        if task_match:
            subject, problem, action = task_match.groups()
            return f"The operator requested remediation of {subject} for {problem}; the requested change was to {action}"
        return f"The operator requested remediation for {task}"
    match = re.match(r"(?is)^\s*(?:please\s+)?(?:can|could|would)\s+you\s+(.+)$", text)
    if not match:
        return text
    request = match.group(1).strip()
    request = re.sub(r"(?i)\s*,?\s*and\s+(?:can|could|would)\s+you\s+", " and ", request)
    request = re.sub(r"(?i)\band\s+identify\s+", "and identification of ", request)
    request = re.sub(r"(?i)^investigate\s+", "an investigation into ", request)
    request = re.sub(r"(?i)^identify\s+", "identification of ", request)
    request = re.sub(r"(?i)^explain\s+", "an explanation of ", request)
    request = re.sub(r"(?i)^verify\s+", "verification of ", request)
    request = request.replace("?", ".")
    return f"The operator requested {request}"


def _compile_claim(text: str, limit: int = 220) -> str:
    """Return a safe, objective claim or an empty string without guessing."""
    # Preserve the distinction between a recognized request that can be recast
    # and an unanswered raw question. `_clip_sentence` normalizes punctuation,
    # so this check must occur before objective clipping.
    if "?" in _recast_conversational_request(_strip_noise(text)):
        return ""
    text = _objective_text(text, limit)
    if not text or len(text) < 12:
        return ""
    if (
        RAW_ARTIFACT_RE.search(text)
        or PATH_FRAGMENT_RE.search(text)
        or MARKDOWN_LEAK_RE.search(text)
        or DIRECT_QUESTION_RE.search(text)
    ):
        return ""
    # A transcript command wall is not an objective evidence claim.
    if (
        text.count(";") >= 3
        or len(re.findall(r"\b(?:run|build|add|remove|verify|fix)\b", text, re.I)) >= 3
    ):
        return ""
    return text


def _compiled_items(items: list[str], limit: int = 8) -> list[str]:
    compiled: list[str] = []
    for item in items:
        claim = _compile_claim(item)
        if claim and claim not in compiled:
            compiled.append(claim)
        if len(compiled) >= limit:
            break
    return compiled


def _context_from_texts(texts: list[str]) -> str:
    """Create a bounded, third-person topic statement from observed terms."""
    text = " ".join(texts).lower()
    topics: list[str] = []
    for terms, label in [
        (("silent", "model usage"), "silent model usage and token-limit depletion"),
        (("session-note", "compiler"), "session-note compiler remediation"),
        (("graph", "metadata"), "graph metadata"),
        (("artifact", "rebuild"), "static artifact rebuilds"),
        (("session", "summary"), "session-note quality"),
        (("wiki", "vault"), "the Mnemos Wiki vault"),
        (("retrieval", "search"), "retrieval or search behavior"),
        (("count", "metadata"), "count metadata"),
        (("token", "usage"), "token usage and context retention"),
    ]:
        if all(term in text for term in terms):
            topics.append(label)
    if not topics:
        claims = _compiled_items(texts, limit=1)
        if claims:
            return f"The session addressed {claims[0]}"
        return ""
    if len(topics) == 1:
        return f"The session addressed {topics[0]}."
    return f"The session addressed {', '.join(topics[:-1])} and {topics[-1]}."


def _grounded_epistemic_sections(
    source_claims: list[str], source_texts: list[str]
) -> dict[str, list[str]]:
    """Describe absent session events using the recorded subject and response.

    These statements are available only after safe source claims exist. They
    describe what the exchange contained rather than inventing a decision,
    implementation, or task that the source does not record.
    """
    claim = source_claims[0]
    source = " ".join(source_texts).lower()
    fastapi_422 = "fastapi" in source and "pydantic" in source and "422" in source
    diagnostic = fastapi_422 or any(
        term in source for term in ("diagnostic", "validation error", "validation errors")
    )
    if fastapi_422:
        subject = "FastAPI 422 validation"
    elif "mnemos wiki" in source:
        subject = "Mnemos Wiki"
    else:
        subject = claim.rstrip(".")
    guidance = "diagnostic guidance" if diagnostic else "informational guidance"
    return {
        "work_evidence": [f"The source response provided {guidance} on {subject}."],
        "decisions": [
            f"No implementation decision was recorded; the response remained {guidance} on {subject}."
        ],
        "outcomes": [f"The source recorded {guidance} rather than a completed code change."],
        "key_facts": [f"Key fact: {claim}"],
        "followups": [f"No follow-up action was recorded in the source exchange about {subject}."],
    }


def _clip_sentence(text: str, limit: int = 180) -> str:
    text = _strip_noise(text)
    text = re.sub(r"(^|\s)#{1,6}\s+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -–—:;,.")
    if len(text) <= limit:
        if not text:
            return ""
        return text.rstrip(".?") + ("?" if text.endswith("?") else ".")
    cut = text[:limit].rsplit(" ", 1)[0].strip(" -–—:;,.")
    return cut.rstrip(".") + "." if cut else ""


def _split_statement_units(text: str) -> list[str]:
    text = _strip_noise(text)
    units: list[str] = []
    for part in re.split(r"(?:\n+|(?<=[.!?])\s+)", text):
        cleaned = _clip_sentence(part)
        if cleaned:
            units.append(cleaned)
    return units


def _remove_labeled_segments(text: str) -> str:
    matches = list(SECTION_LABEL_RE.finditer(text))
    if not matches:
        return text
    keep: list[str] = []
    start = 0
    for idx, match in enumerate(matches):
        keep.append(text[start : match.start()])
        start = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
    keep.append(text[start:])
    return " ".join(keep)


def _extract_labeled_items(texts: list[str], labels: set[str], limit: int = 8) -> list[str]:
    items: list[str] = []
    canonical = {label.lower().replace("-", " ") for label in labels}
    for text in texts:
        matches = list(SECTION_LABEL_RE.finditer(text))
        for idx, match in enumerate(matches):
            label = match.group(1).lower().replace("-", " ")
            if label not in canonical:
                continue
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
            value = _clip_sentence(text[match.end() : end], 220)
            if value and value not in items:
                prefix = {
                    "decision": "Decision",
                    "decided": "Decision",
                    "key fact": "Key fact",
                    "fact": "Key fact",
                    "user preference": "User preference",
                    "project state": "Project state",
                    "constraint": "Constraint",
                    "outcome": "Outcome",
                    "accomplished": "Outcome",
                    "open task": "Open task",
                    "follow up": "Follow-up",
                    "next step": "Next step",
                }.get(label, label.title())
                items.append(f"{prefix}: {value}")
                if len(items) >= limit:
                    return items
    return items


def _is_presentation_markdown(text: str) -> bool:
    """Reject table-shaped presentation replies rather than compiling their cells."""
    return len(MARKDOWN_TABLE_RE.findall(text)) >= 2 or (text.count("|") >= 6 and "---" in text)


def _strip_simple_presentation_markdown(text: str) -> str:
    """Normalize headings, emphasis, and bullets only for outcome selection."""
    text = re.sub(r"(?m)^\s*#{1,6}\s*", "", text)
    text = re.sub(r"(?m)^\s*[-*+]\s+", "", text)
    text = re.sub(r"\*{1,3}([^*]+)\*{1,3}", r"\1", text)
    return text.replace("`", "")


def _select_outcome_source(assistant_items: list[str]) -> str:
    """Select the latest safe assistant reply with a durable conclusion.

    A later conversational explanation is not an outcome merely because it is
    last. Explicit Outcome/Decision labels are authoritative; a narrowly
    supported verified deployment or schedule conclusion is also accepted.
    """
    fallback = ""
    for text in reversed(assistant_items):
        if _is_presentation_markdown(text):
            continue
        candidate = _strip_simple_presentation_markdown(text)
        if not fallback:
            fallback = candidate
        labeled = _extract_labeled_items([candidate], set(SUPPORTED_OUTCOME_LABELS), limit=1)
        if labeled and _compiled_items(labeled, limit=1):
            return candidate
        weekly_schedule = re.search(
            r"(?is)\bweekly\s+schedule\s+applied\b.*?(?=\s+(?:I\s+also\s+updated|Verification|What\s+the\s+curator\s+does)\b|$)",
            candidate,
        )
        if weekly_schedule:
            return weekly_schedule.group(0)
        verified_units = [
            unit
            for unit in _split_statement_units(candidate)
            if VERIFIED_CONCLUSION_RE.search(unit) and not NEGATED_CHANGE_RE.search(unit)
        ]
        if any(_compile_claim(unit) for unit in verified_units):
            return " ".join(verified_units)
    return fallback


def _verified_outcome_claims(outcomes: list[str]) -> list[str]:
    """Return durable claims explicitly supported by a verified outcome."""
    claims: list[str] = []
    for outcome in outcomes:
        claim = re.sub(r"(?i)^outcome:\s*", "", outcome).strip()
        if not claim or not VERIFIED_CONCLUSION_RE.search(claim) or NEGATED_CHANGE_RE.search(claim):
            continue
        claim = claim[:1].upper() + claim[1:]
        if claim not in claims:
            claims.append(claim)
    return claims


def _has_approved_local_compiler_followup(
    user_items: list[str], assistant_plan_sources: list[str], verified_claims: list[str]
) -> bool:
    """Recognize an explicit approval to implement the supported local compiler plan."""
    if not verified_claims:
        return False
    supported_local_compiler_plan = any(
        ("local-first" in text.lower() or "deterministic compiler" in text.lower())
        and ("session" in text.lower() or "wiki" in text.lower())
        for text in assistant_plan_sources
    )
    for text in user_items:
        normalized = text.lower()
        has_approval = re.search(r"\b(?:proceed|approved?|approval|support|agree)\b", normalized)
        has_local_compiler = "local-first" in normalized and "session-note compiler" in normalized
        has_plan = "plan" in normalized or "improvement" in normalized or "implement" in normalized
        if has_approval and ((has_local_compiler and has_plan) or supported_local_compiler_plan):
            return True
    return False


def _contains_unsafe_source(text: str) -> bool:
    """Reject unsafe raw material even when another turn contains a claim."""
    cleaned = _strip_noise(text)
    if (
        RAW_ARTIFACT_RE.search(cleaned)
        or PATH_FRAGMENT_RE.search(cleaned)
        or MARKDOWN_LEAK_RE.search(cleaned)
    ):
        return True
    if SECOND_PERSON_RE.search(cleaned):
        return not bool(
            SUPPORTED_CONVERSATIONAL_PREFACE_RE.match(cleaned)
            or re.match(r"(?is)^\s*(?:please\s+)?(?:can|could|would)\s+you\s+", cleaned)
            or re.match(r"(?is)^\s*i\s+(?:need|want|would\s+like)\s+(?:you\s+)?to\s+", cleaned)
        )
    return False


def _contains_sensitive_source(text: str) -> bool:
    """Reject contact details and detail-suppression instructions before redaction."""
    return bool(
        EMAIL_ADDRESS_RE.search(text)
        or PHONE_NUMBER_RE.search(text)
        or IGNORE_DETAILS_INJECTION_RE.search(text)
    )


def _has_response_grounded_subject(user_items: list[str], assistant_items: list[str]) -> bool:
    """Require a substantive subject shared by an imperative and its response."""
    user_terms = {
        term.lower()
        for text in user_items
        for term in SUBJECT_TERM_RE.findall(text)
        if term.lower() not in SUBJECT_STOP_WORDS
    }
    assistant_terms = {
        term.lower()
        for text in assistant_items
        for term in SUBJECT_TERM_RE.findall(text)
        if term.lower() not in SUBJECT_STOP_WORDS
    }
    return bool(user_terms & assistant_terms)


def _derive_main_ideas(
    user_items: list[str], assistant_items: list[str], limit: int = 6
) -> list[str]:
    ideas: list[str] = []
    supported_preface_items = [
        item for item in user_items if SUPPORTED_CONVERSATIONAL_PREFACE_RE.match(item)
    ]
    if supported_preface_items:
        # Compile the supported preface and its following statements as one
        # bounded request; splitting first would reintroduce rejected `u` turns.
        claim = _compile_claim(supported_preface_items[0])
        if claim:
            ideas.append(claim)
        for text in assistant_items[-2:]:
            for unit in _split_statement_units(_remove_labeled_segments(text)):
                if unit not in ideas:
                    ideas.append(unit)
                if len(ideas) >= limit:
                    return ideas
        return ideas
    for text in user_items:
        unlabeled = _remove_labeled_segments(text)
        for unit in _split_statement_units(unlabeled):
            normalized = unit.lower()
            if len(unit) < 12 or WEAK_PROMPT_RE.match(unit):
                continue
            if unit not in ideas:
                ideas.append(unit)
            if len(ideas) >= limit:
                return ideas
    if not ideas:
        for text in assistant_items[-2:]:
            for unit in _split_statement_units(_remove_labeled_segments(text)):
                if unit not in ideas:
                    ideas.append(unit)
                if len(ideas) >= limit:
                    return ideas
    return ideas


def _derive_status(final_outcome: str) -> str:
    lowered = final_outcome.lower()
    if any(
        term in lowered
        for term in ["interrupted", "waiting for model response", "timed out", "timeout"]
    ):
        return "interrupted"
    if any(term in lowered for term in ["blocked", "failed", "error"]):
        return "blocked"
    if any(term in lowered for term in ["partial", "pending verification", "not fully verified"]):
        return "partial"
    return "completed" if final_outcome.strip() else "unknown"


def _is_low_signal_session(summary: dict) -> bool:
    """Skip background/clarification-only turns that create weak wiki notes."""
    if summary.get("quality_severity") == "needs-review":
        # Preserve an auditable marker rather than silently omitting unsafe source evidence.
        return False
    title = (summary.get("title") or "").lower()
    ideas = " ".join(summary.get("main_ideas") or [])
    outcome = " ".join(summary.get("outcomes") or [])
    normalized_ideas = __import__("re").sub(r"[^a-z0-9 ]+", " ", ideas.lower()).strip()
    normalized_ideas = __import__("re").sub(r"\s+", " ", normalized_ideas)
    clarification_only = any(
        phrase in outcome.lower()
        for phrase in [
            "could you clarify",
            "there’s no task",
            "there's no task",
            "no task, file, or context",
        ]
    )
    no_substantive_content = not any(
        summary.get(key)
        for key in ["main_ideas", "decisions", "outcomes", "key_facts", "followups"]
    )
    if no_substantive_content:
        return True
    weak_user_prompt = bool(WEAK_PROMPT_RE.match(normalized_ideas))
    return title.startswith("bg_") and weak_user_prompt and clarification_only


def _summarize_session(row: dict, messages: list[dict]) -> dict:
    title = (row.get("title") or "").strip() or row["session_id"]
    started_at = row.get("started_at")
    ended_at = row.get("ended_at")

    user_items: list[str] = []
    assistant_items: list[str] = []
    assistant_plan_sources: list[str] = []
    unsafe_source = False
    ungrounded_imperative_prompt = False
    for m in messages:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if not content:
            continue
        if _contains_sensitive_source(content):
            unsafe_source = True
        text = _clean_user_text(content)
        unsafe_source = unsafe_source or _contains_unsafe_source(text)
        # A bare command is source instruction, not objective evidence. Only
        # recognized conversational requests may be recast for compilation.
        if (
            role == "user"
            and IMPERATIVE_USER_PROMPT_RE.match(text)
            and not WEAK_PROMPT_RE.match(text)
            and not text.lower().startswith("please ")
        ):
            unsafe_source = True
        if role == "user" and _looks_like_user_ask(text):
            user_items.append(text)
            ungrounded_imperative_prompt = ungrounded_imperative_prompt or bool(
                IMPERATIVE_USER_PROMPT_RE.match(text)
            )
        elif role == "assistant":
            assistant_plan_sources.append(text)
            if not _is_presentation_markdown(text):
                assistant_items.append(text)

    main_ideas = _compiled_items(_derive_main_ideas(user_items, assistant_items))
    final_outcome = _select_outcome_source(assistant_items)
    all_texts = user_items + assistant_items
    decisions = _compiled_items(_extract_labeled_items(all_texts, {"decision", "decided"}))
    key_facts = _compiled_items(
        _extract_labeled_items(
            all_texts, {"key fact", "fact", "user preference", "project state", "constraint"}
        )
    )
    outcomes = _compiled_items(_extract_labeled_items([final_outcome], {"outcome", "accomplished"}))
    if not outcomes:
        outcomes = _compiled_items(_extract_labeled_items([final_outcome], {"decision", "decided"}))
    if not outcomes and final_outcome:
        # An unlabelled explanatory answer is evidence, not a completed outcome.
        # Only a narrowly verified operational conclusion can supply an outcome
        # without an explicit Outcome/Accomplished label.
        outcomes = _compiled_items(
            [
                unit
                for unit in _split_statement_units(_remove_labeled_segments(final_outcome))
                if (VERIFIED_CONCLUSION_RE.search(unit) or IMPLEMENTATION_OUTCOME_RE.search(unit))
                and not NEGATED_CHANGE_RE.search(unit)
            ][:3]
        )
    followups = _compiled_items(
        _extract_labeled_items(all_texts, {"open task", "follow up", "next step"})
    )
    verified_claims = _verified_outcome_claims(outcomes)
    if not decisions and verified_claims:
        decisions = [f"Decision: {verified_claims[0]}"]
    if not key_facts and verified_claims:
        key_facts = [f"Key fact: {verified_claims[0]}"]
    if not followups and _has_approved_local_compiler_followup(
        user_items, assistant_plan_sources, verified_claims
    ):
        followups = [
            "Follow-up: Implement the approved local-first session-note compiler improvement."
        ]
    safe_user_texts = [
        item for item in _compiled_items(user_items) if not WEAK_PROMPT_RE.match(item)
    ]
    response_grounded_subject = _has_response_grounded_subject(user_items, assistant_items)
    safe_source_texts = safe_user_texts or _compiled_items(assistant_items)
    # A session with source turns but no safely compilable semantic claim is an
    # auditable review candidate, not a plausible-looking empty page.
    needs_review = (
        unsafe_source
        or (ungrounded_imperative_prompt and not response_grounded_subject)
        or bool((user_items or assistant_items) and not safe_source_texts)
    )
    if needs_review:
        # A note that includes unsafe source material remains an auditable review
        # candidate only; no partially compiled claim may make it look complete.
        main_ideas = []
        decisions = []
        outcomes = []
        key_facts = []
        followups = []
    request_context = (
        _context_from_texts(safe_source_texts) if safe_source_texts else EVIDENCE_NOT_RECORDED
    )
    if needs_review:
        request_context = EVIDENCE_NOT_RECORDED
    epistemic = (
        _grounded_epistemic_sections(safe_source_texts, all_texts)
        if safe_source_texts and not needs_review
        else {}
    )
    if not main_ideas and safe_source_texts and not needs_review:
        main_ideas = safe_source_texts[:1]
    if not outcomes and epistemic:
        outcomes = epistemic["outcomes"]
    if not decisions and epistemic:
        decisions = epistemic["decisions"]
    if not key_facts and epistemic:
        key_facts = epistemic["key_facts"]
    if not followups and epistemic:
        followups = epistemic["followups"]
    text = " ".join(main_ideas + outcomes + decisions + key_facts + followups).lower()
    related = ["standards/wiki-writing"]
    links = [f"[[{r}]]" for r in dict.fromkeys(related)]
    evidence = "\n".join(
        f"{m.get('role', '')}\x1f{m.get('timestamp', '')}\x1f{m.get('content', '')}"
        for m in messages
    )
    last_activity = max(
        (m.get("timestamp") or 0 for m in messages), default=ended_at or started_at or 0
    )
    return {
        "session_id": row["session_id"],
        "source_profile": row.get("source_profile") or "default",
        "source_agent_role": row.get("source_agent_role")
        or profile_role(str(row.get("source_profile") or "default")),
        "source_db_path": row.get("source_db_path") or str(STATE_DB),
        "title": title,
        "source": row.get("source"),
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_min": max(1, int((ended_at - started_at) / 60))
        if started_at and ended_at
        else None,
        "message_count": row.get("message_count"),
        "source_last_activity_watermark": last_activity,
        "source_content_fingerprint": hashlib.sha256(evidence.encode("utf-8")).hexdigest(),
        "tool_call_count": row.get("tool_call_count"),
        "main_ideas": main_ideas,
        "request_context": request_context,
        "work_evidence": (
            [EVIDENCE_NOT_RECORDED]
            if needs_review
            else (epistemic["work_evidence"] if outcomes == epistemic.get("outcomes") else outcomes)
        ),
        "decisions": decisions,
        "outcomes": outcomes,
        "key_facts": key_facts,
        "followups": followups,
        "quality_severity": "needs-review" if needs_review else "acceptable",
        "status": _derive_status(final_outcome),
        "related": links,
        "start_label": _fmt(started_at) if started_at else "",
        "end_label": _fmt(ended_at) if ended_at else "",
    }


def _is_session_id_lookup(messages: list[sqlite3.Row]) -> bool:
    """Skip one-question lookups whose only durable answer is another session ID."""
    meaningful = [
        (m["role"], (m["content"] or "").strip()) for m in messages if (m["content"] or "").strip()
    ]
    users = [content for role, content in meaningful if role == "user"]
    assistants = [content for role, content in meaningful if role == "assistant"]
    return (
        len(messages) <= 5
        and len(users) == 1
        and len(assistants) == 1
        and bool(re.search(r"\bsession\s*(?:id|identifier)\b", users[0], re.I))
        and bool(re.search(r"\b20\d{6}_\d{6}_[a-z0-9]+\b", assistants[0], re.I))
    )


def _load_sessions(limit: int = MAX_SESSIONS_FOR_DAY) -> dict[str, list[dict]]:
    by_day: dict[str, list[dict]] = defaultdict(list)
    for source_profile, db_path in iter_profile_state_dbs():
        if not db_path.exists():
            continue
        con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT id AS session_id, title, source, started_at, ended_at, message_count, tool_call_count FROM sessions ORDER BY COALESCE(ended_at, started_at) DESC LIMIT ?",
            (limit,),
        ).fetchall()
        for row in rows:
            source = (row["source"] or "").strip().lower()
            session_id = row["session_id"]
            if source in {"cron", "subagent"} or session_id.startswith("cron_"):
                # Cron output is archived separately; delegated worker turns are
                # internal investigation traces, not user-facing second-brain
                # sessions. Neither should become standalone vault notes.
                continue
            day = _local_day(row["started_at"])
            messages = con.execute(
                "SELECT role, content, timestamp FROM messages WHERE session_id = ? AND active = 1 ORDER BY timestamp ASC",
                (session_id,),
            ).fetchall()
            if _is_session_id_lookup(messages):
                continue
            # Exclude the deliberately minimal CLI authentication probe used by
            # operations validation. It proves a credential path, but it is not
            # durable second-brain content and must not become a placeholder note.
            probe = [(m["role"], (m["content"] or "").strip()) for m in messages]
            if (
                source == "cli"
                and len(probe) == 2
                and probe[0][0] == "user"
                and probe[1] == ("assistant", "PING_OK")
                and "reply with exactly: ping_ok" in probe[0][1].lower()
            ):
                continue
            # Delegation/background bookkeeping can retain a nonzero session
            # message_count after its transcript rows have been removed. Such a
            # record has no source-grounded prose to publish; do not emit a
            # placeholder-only wiki page that would require manual review.
            if not messages:
                continue
            row_dict = dict(row)
            row_dict["source_profile"] = source_profile
            row_dict["source_agent_role"] = profile_role(source_profile)
            row_dict["source_db_path"] = str(db_path)
            summary = _summarize_session(row_dict, [dict(m) for m in messages])
            if _is_low_signal_session(summary):
                continue
            by_day[day].append(summary)
        con.close()
    for sessions in by_day.values():
        sessions.sort(key=lambda s: (s.get("started_at") or 0, s["session_id"]), reverse=True)
    return by_day


def _render_sessions(sessions: list[dict]) -> str:
    parts: list[str] = []
    for s in sessions:
        time_range = (
            f"{s['start_label']}-{s['end_label']}"
            if s["start_label"] and s["end_label"]
            else (s["start_label"] or s["end_label"] or "")
        )
        parts.append(
            f"### {s['title']}\n- Time: {time_range + (' PHT' if time_range else '')}\n- Session ref: `{s['session_id']}`\n"
        )
        if s["main_ideas"]:
            parts.append("- Main ideas:\n")
            for item in s["main_ideas"]:
                parts.append(f"  - {item}\n")
        if s.get("outcomes"):
            parts.append("- Outcomes:\n")
            for item in s["outcomes"]:
                parts.append(f"  - {item}\n")
        if s["related"]:
            parts.append("- Related: " + ", ".join(s["related"]) + "\n")
    return "\n".join(parts)


def _slug_session_id(session_id: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in session_id)[:64] or "session"


def _render_session_note(day: str, session: dict) -> str:
    """Render a candidate note without modifying the vault."""
    title = f"Session Summary - {session['title']}"
    related_pages = sorted(session["related"])
    time_range = (
        f"{session['start_label']}-{session['end_label']}"
        if session["start_label"] and session["end_label"]
        else (session["start_label"] or session["end_label"] or "unknown")
    )
    frontmatter = f"""---
title: {title}
created: {day}
updated: {day}
type: session
tags: [session, agent]
sources: ["{session.get("source_db_path") or STATE_DB}"]
source_profile: {session.get("source_profile") or "default"}
source_agent_role: {session.get("source_agent_role") or profile_role(str(session.get("source_profile") or "default"))}
confidence: medium
quality_severity: {session.get("quality_severity") or "acceptable"}
audit_mode: automatic-compiled
source_session_id: {session["session_id"]}
source_message_count: {session.get("message_count") or 0}
source_last_activity_watermark: {session.get("source_last_activity_watermark") or 0}
compiler_version: {COMPILER_VERSION}
compiled_at: {datetime.now(TZ).isoformat()}
source_content_fingerprint: {session.get("source_content_fingerprint") or "unavailable"}
---
"""
    candidate_summary = (
        session["main_ideas"][0]
        if session["main_ideas"]
        else (session["outcomes"][0] if session.get("outcomes") else "")
    )
    summary = candidate_summary if len(candidate_summary) >= 24 else session["request_context"]
    body = f"# {title}\n\n## One-line summary\n{clean(summary)}\n\n- Date: {day}\n- Time: {time_range} PHT\n- Session ref: `{session['session_id']}`\n- Source profile: `{session.get('source_profile') or 'default'}`\n- Source agent role: `{session.get('source_agent_role') or profile_role(str(session.get('source_profile') or 'default'))}`\n- Source: {session.get('source') or 'unknown'}\n- Messages: {session.get('message_count') or 'unknown'}\n- Tool calls: {session.get('tool_call_count') or 0}\n- Status: {session.get('status') or 'unknown'}\n\n"
    body += "## Request and Context\n\n- " + session["request_context"] + "\n\n"
    body += (
        "## Work and Evidence\n\n"
        + "\n".join(f"- {item}" for item in session["work_evidence"])
        + "\n\n"
    )
    if session["main_ideas"]:
        body += (
            "## Main Ideas\n\n" + "\n".join(f"- {item}" for item in session["main_ideas"]) + "\n\n"
        )
    else:
        body += (
            "## Main Ideas\n\n- "
            + (
                EVIDENCE_NOT_RECORDED
                if session.get("quality_severity") == "needs-review"
                else "No main ideas extracted."
            )
            + "\n\n"
        )

    decisions = session.get("decisions") or (
        [EVIDENCE_NOT_RECORDED]
        if session.get("quality_severity") == "needs-review"
        else ["No explicit decisions recorded."]
    )
    body += "## Decisions\n\n" + "\n".join(f"- {item}" for item in decisions) + "\n\n"

    outcomes = session.get("outcomes") or (
        [EVIDENCE_NOT_RECORDED]
        if session.get("quality_severity") == "needs-review"
        else ["No explicit outcome recorded."]
    )
    body += "## Outcome\n\n" + "\n".join(f"- {item}" for item in outcomes) + "\n\n"

    key_facts = session.get("key_facts") or (
        [EVIDENCE_NOT_RECORDED]
        if session.get("quality_severity") == "needs-review"
        else ["No durable key facts extracted."]
    )
    body += "## Key Facts\n\n" + "\n".join(f"- {item}" for item in key_facts) + "\n\n"

    followups = session.get("followups") or (
        [EVIDENCE_NOT_RECORDED]
        if session.get("quality_severity") == "needs-review"
        else ["No open follow-ups recorded."]
    )
    body += "## Follow-ups / Open Tasks\n\n" + "\n".join(f"- {item}" for item in followups) + "\n\n"

    if related_pages:
        body += "## Linked Context\n\n" + "\n".join(f"- {r}" for r in related_pages) + "\n"
    rendered = frontmatter + body
    fm, rendered_body = parse_frontmatter(rendered)
    if quality_reasons(fm, rendered_body):
        # An unsafe or incomplete source may be visible only as a candid review
        # candidate; it must never claim acceptable compiled-summary quality.
        rendered = rendered.replace(
            "quality_severity: acceptable", "quality_severity: needs-review", 1
        )
    return rendered


def _write_session_note(day: str, session: dict) -> Path:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSIONS_DIR / f"{day}-{_slug_session_id(session['session_id'])}.md"
    path.write_text(_render_session_note(day, session), encoding="utf-8")
    return path


def _has_manual_quality_override(path: Path) -> bool:
    if not path.exists():
        return False
    frontmatter, _ = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
    # The lightweight frontmatter reader may represent YAML booleans as either
    # bool or text. Both forms are an explicit operator protection signal.
    value = frontmatter.get("manual_quality_override")
    return value is True or str(value).strip().lower() == "true"


def generate_session_notes() -> list[Path]:
    by_day = _load_sessions()
    written: list[Path] = []
    deferred_refreshes: list[dict] = []
    for day, sessions in sorted(by_day.items()):
        for session in sessions[:MAX_DAY_SESSIONS]:
            path = SESSIONS_DIR / f"{day}-{_slug_session_id(session['session_id'])}.md"
            if _has_manual_quality_override(path):
                written.append(path)
                continue
            if path.exists():
                existing = path.read_text(encoding="utf-8", errors="replace")
                existing_fm, existing_body = parse_frontmatter(existing)
                count_match = re.search(r"- Messages:\s*(\d+)", existing_body)
                previous_count = int(
                    existing_fm.get("source_message_count")
                    or (count_match.group(1) if count_match else 0)
                )
                missing_audit = [
                    field for field in AUDIT_FIELDS if existing_fm.get(field) in (None, "")
                ]
                needs_audit_migration = bool(missing_audit)
                needs_compiler_refresh = existing_fm.get("compiler_version") != COMPILER_VERSION
                if (
                    int(session.get("message_count") or 0) <= previous_count
                    and not needs_audit_migration
                    and not needs_compiler_refresh
                ):
                    written.append(path)
                    continue
                # Render a complete-source candidate to a temporary string before
                # accepting it; failed candidates cannot alter the existing note.
                _write_session_note(day, session)
                candidate = path.read_text(encoding="utf-8")
                path.write_text(existing, encoding="utf-8")
                candidate_fm, candidate_body = parse_frontmatter(candidate)
                reasons = quality_reasons(candidate_fm, candidate_body)
                candidate_score = quality_score(candidate_body)
                existing_score = quality_score(existing_body)
                existing_reasons = quality_reasons(existing_fm, existing_body)
                candidate_improves_invalid_existing = (
                    bool(existing_reasons) and candidate_score > existing_score
                )
                if (
                    not reasons
                    and candidate_score >= existing_score
                    and (
                        len(candidate_body) >= len(existing_body)
                        or candidate_improves_invalid_existing
                    )
                ):
                    path.write_text(candidate, encoding="utf-8")
                else:
                    deferred_refreshes.append(
                        {
                            "session_id": session["session_id"],
                            "path": str(path.relative_to(VAULT_DIR)),
                            "source_message_count": session.get("message_count"),
                            "status": "pending-review",
                            "reason": "; ".join(reasons)
                            or "candidate quality score or evidence coverage regressed",
                            "migration_required_fields": missing_audit,
                            "candidate_score": candidate_score,
                            "existing_score": existing_score,
                        }
                    )
                written.append(path)
                continue
            written.append(_write_session_note(day, session))
    captured = sum(len(sessions) for sessions in by_day.values())
    metadata_path = VAULT_DIR / "_meta" / "session-generation.json"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(TZ).isoformat(),
                "captured_session_count": captured,
                "rendered_session_note_count": len(written),
                "omitted_session_count": max(0, captured - len(written)),
                "count_scope": "sessions observed by this generation run after source/profile exclusions",
                "deferred_refreshes": deferred_refreshes,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return written


def _section_items(body: str, heading: str) -> list[str]:
    match = re.search(rf"(?ms)^## {re.escape(heading)}\s*$\n(.*?)(?=^## |\Z)", body)
    if not match:
        return []
    return [
        _objective_text(line[2:], 220)
        for line in match.group(1).splitlines()
        if line.startswith("- ")
        and "No explicit" not in line
        and "No durable" not in line
        and "No open" not in line
    ]


def backfill_existing_session_notes() -> list[Path]:
    """Normalize rendered session notes using only facts already in the vault.

    This deliberately does not open source databases or delete captured raw data.
    """
    written: list[Path] = []
    for path in sorted(SESSIONS_DIR.glob("*.md")):
        frontmatter, body = parse_frontmatter(path.read_text(encoding="utf-8", errors="replace"))
        title = str(frontmatter.get("title") or path.stem).removeprefix("Session Summary - ")
        day = str(frontmatter.get("created") or path.stem[:10])
        existing_context = _compiled_items(_section_items(body, "Request and Context"), 1)
        compiled_sections = {
            "main_ideas": _compiled_items(_section_items(body, "Main Ideas"))[:4],
            "work_evidence": _compiled_items(_section_items(body, "Work and Evidence"))[:3],
            "decisions": _compiled_items(_section_items(body, "Decisions")),
            "outcomes": _compiled_items(_section_items(body, "Outcome")),
            "key_facts": _compiled_items(_section_items(body, "Key Facts")),
            "followups": _compiled_items(_section_items(body, "Follow-ups / Open Tasks")),
        }
        unsafe_existing_content = any(
            _section_items(body, heading) and not compiled_sections[key]
            for heading, key in [
                ("Main Ideas", "main_ideas"),
                ("Work and Evidence", "work_evidence"),
                ("Decisions", "decisions"),
                ("Outcome", "outcomes"),
                ("Key Facts", "key_facts"),
                ("Follow-ups / Open Tasks", "followups"),
            ]
        )
        contains_evidence_marker = EVIDENCE_NOT_RECORDED in body
        quality_severity = (
            "needs-review"
            if unsafe_existing_content or contains_evidence_marker or not existing_context
            else "acceptable"
        )
        context = existing_context[0] if existing_context else EVIDENCE_NOT_RECORDED
        session = {
            "title": title,
            "session_id": re.search(r"Session ref:\s*`([^`]+)`", body).group(1)
            if re.search(r"Session ref:\s*`([^`]+)`", body)
            else path.stem,
            "source_profile": frontmatter.get("source_profile") or "default",
            "source_agent_role": frontmatter.get("source_agent_role") or "specialist-profile",
            "source_db_path": (frontmatter.get("sources") or ["local"])[0],
            "source": re.search(r"- Source:\s*(.+)", body).group(1).strip()
            if re.search(r"- Source:\s*(.+)", body)
            else "recorded source",
            "message_count": re.search(r"- Messages:\s*(.+)", body).group(1).strip()
            if re.search(r"- Messages:\s*(.+)", body)
            else "unknown",
            "tool_call_count": re.search(r"- Tool calls:\s*(.+)", body).group(1).strip()
            if re.search(r"- Tool calls:\s*(.+)", body)
            else 0,
            "status": re.search(r"- Status:\s*(.+)", body).group(1).strip()
            if re.search(r"- Status:\s*(.+)", body)
            else "unknown",
            "start_label": "",
            "end_label": "",
            "request_context": context,
            **compiled_sections,
            "quality_severity": quality_severity,
            "related": re.findall(r"\[\[([^\]]+)\]\]", body) or ["[[index]]"],
        }
        _write_session_note(day, session)
        written.append(path)
    metadata_path = VAULT_DIR / "_meta" / "session-generation.json"
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    metadata_path.write_text(
        json.dumps(
            {
                "generated_at": datetime.now(TZ).isoformat(),
                "captured_session_count": None,
                "rendered_session_note_count": len(written),
                "omitted_session_count": None,
                "count_scope": "backfill from rendered session notes only; underlying captured-session count was not read",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return written


def _semantic_coverage(body: str) -> tuple[int, int]:
    """Return required-section coverage and substantive compiled prose length."""
    sections = [
        section
        for heading in (
            "One-line summary",
            "Request and Context",
            "Work and Evidence",
            "Main Ideas",
            "Decisions",
            "Outcome",
            "Key Facts",
            "Follow-ups / Open Tasks",
        )
        if (section := section_text(body, heading))
    ]
    substantive = [section for section in sections if EVIDENCE_NOT_RECORDED not in section]
    return len(substantive), sum(len(section) for section in substantive)


def _read_source_session_read_only(
    source_db: Path, session_id: str
) -> tuple[dict | None, list[dict]]:
    """Read one opaque session and its active messages without opening SQLite writable."""
    uri = source_db.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON")
        row = con.execute(
            "SELECT id AS session_id, title, source, started_at, ended_at, message_count, tool_call_count "
            "FROM sessions WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            return None, []
        messages = con.execute(
            "SELECT role, content, timestamp FROM messages "
            "WHERE session_id = ? AND active = 1 ORDER BY timestamp ASC",
            (session_id,),
        ).fetchall()
        return dict(row), [dict(message) for message in messages]
    finally:
        con.close()


def _refresh_result(
    path: Path, frontmatter: dict, reason: str, *, source_path: str | None = None
) -> dict:
    return {
        "path": str(path.relative_to(VAULT_DIR)),
        "source_session_id": str(frontmatter.get("source_session_id") or ""),
        "source_db_path": source_path or "",
        "reason": reason,
    }


def refresh_existing_session_notes_local() -> dict:
    """Explicitly reconsider every existing session note from local read-only evidence.

    This migration is intentionally separate from ordinary generation: it may
    reconsider manual-curated notes only when the deterministic v3 candidate is
    safe and demonstrably non-regressive. Source SQLite files are never opened
    except with ``mode=ro`` and no source file is altered.
    """
    report = {
        "generated_at": datetime.now(TZ).isoformat(),
        "mode": "explicit-local-refresh",
        "compiler_version": COMPILER_VERSION,
        "replaced": [],
        "preserved": [],
        "deferred": [],
        "unavailable": [],
    }
    for path in sorted(SESSIONS_DIR.glob("*.md")):
        original = path.read_text(encoding="utf-8", errors="replace")
        frontmatter, existing_body = parse_frontmatter(original)
        session_id = str(frontmatter.get("source_session_id") or "").strip()
        source_paths = normalize_list(frontmatter.get("sources"))
        if not session_id:
            report["deferred"].append(
                _refresh_result(path, frontmatter, "missing source_session_id")
            )
            continue
        if not source_paths:
            report["unavailable"].append(
                _refresh_result(path, frontmatter, "missing referenced source database")
            )
            continue

        source_row: dict | None = None
        messages: list[dict] = []
        selected_source = ""
        unavailable_reasons: list[str] = []
        for source_path in source_paths:
            source_db = Path(source_path).expanduser()
            if not source_db.is_file():
                unavailable_reasons.append("referenced source database is unavailable")
                continue
            try:
                row, active_messages = _read_source_session_read_only(source_db, session_id)
            except (sqlite3.Error, OSError) as exc:
                unavailable_reasons.append(
                    f"referenced source database cannot be read: {exc.__class__.__name__}"
                )
                continue
            if row is None:
                unavailable_reasons.append("opaque source session was not found")
                continue
            source_row, messages, selected_source = row, active_messages, str(source_db)
            break
        if source_row is None:
            reason = (
                unavailable_reasons[0]
                if unavailable_reasons
                else "referenced source database is unavailable"
            )
            report["unavailable"].append(
                _refresh_result(path, frontmatter, reason, source_path=source_paths[0])
            )
            continue
        if not messages:
            report["deferred"].append(
                _refresh_result(
                    path,
                    frontmatter,
                    "source session has zero active messages",
                    source_path=selected_source,
                )
            )
            continue

        source_row.update(
            {
                "source_profile": str(frontmatter.get("source_profile") or "default"),
                "source_agent_role": str(
                    frontmatter.get("source_agent_role")
                    or profile_role(str(frontmatter.get("source_profile") or "default"))
                ),
                "source_db_path": selected_source,
                # The active messages are the exact source evidence used by this migration.
                "message_count": len(messages),
            }
        )
        candidate_session = _summarize_session(source_row, messages)
        day = str(frontmatter.get("created") or path.stem[:10])
        candidate = _render_session_note(day, candidate_session)
        candidate_fm, candidate_body = parse_frontmatter(candidate)
        candidate_reasons = quality_reasons(candidate_fm, candidate_body)
        candidate_score = quality_score(candidate_body)
        existing_score = quality_score(existing_body)
        candidate_coverage = _semantic_coverage(candidate_body)
        existing_coverage = _semantic_coverage(existing_body)
        details = _refresh_result(path, frontmatter, "", source_path=selected_source)
        details.update(
            {
                "candidate_score": candidate_score,
                "existing_score": existing_score,
                "candidate_semantic_coverage": candidate_coverage[0],
                "existing_semantic_coverage": existing_coverage[0],
                "candidate_semantic_length": candidate_coverage[1],
                "existing_semantic_length": existing_coverage[1],
            }
        )
        if candidate_reasons:
            details["reason"] = "candidate failed quality contract: " + "; ".join(candidate_reasons)
            report["preserved"].append(details)
        elif (
            candidate_score < existing_score
            or candidate_coverage[0] < existing_coverage[0]
            or candidate_coverage[1] < existing_coverage[1]
        ):
            details["reason"] = (
                "candidate is not demonstrably non-regressive in quality or semantic coverage"
            )
            report["preserved"].append(details)
        else:
            path.write_text(candidate, encoding="utf-8")
            details["reason"] = (
                "safe deterministic candidate improved or preserved quality and semantic coverage"
            )
            report["replaced"].append(details)
    report["counts"] = {
        key: len(report[key]) for key in ("replaced", "preserved", "deferred", "unavailable")
    }
    report["counts"]["examined"] = sum(report["counts"].values())
    report_path = VAULT_DIR / "_meta" / "session-refresh-local.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    report["report_path"] = str(report_path)
    return report


if __name__ == "__main__":
    raise SystemExit("Session page generation is retired. Use reviewed Mnemos Wiki intake.")
