"""Optional imports from reviewed local fixtures. No account discovery."""

from __future__ import annotations
from collections import defaultdict, Counter
from wiki_common import parse_frontmatter
from datetime import datetime
import json
from pathlib import Path
import re
import yaml
from zoneinfo import ZoneInfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
VAULT_DIR = PROJECT_ROOT / "vault"
INPUT = PROJECT_ROOT / "runtime/imports"
TZ = ZoneInfo("Asia/Manila")
DATE_LABEL = datetime.now(TZ).date().isoformat()


def iter_profile_cron_output_dirs():
    return [("default", INPUT / "cron/output")] + [
        (p.name, p / "cron/output")
        for p in (INPUT / "profiles").glob("*")
        if p.is_dir() and not p.is_symlink()
    ]


def profile_role(profile_name: str) -> str:
    return {
        "default": "orchestrator",
        "researcher": "research-specialist",
    }.get(profile_name, "specialist-profile")


CRON_ERROR_RE = re.compile(
    r'(?im)(^\*\*Status:\*\*\s*script failed\b|^Script timed out\b|^Traceback \(most recent call last\):|^ERROR\b|uncaught exception|exit code\s*[:=]\s*[1-9]|last_status["\']?\s*[:=]\s*["\']?error)'
)
CRON_CRITICAL_RE = re.compile(
    r'(?i)\b(severity["\']?\s*[:=]\s*["\']?critical\b|operational[_ -]?critical\s*[:=]\s*(?:true|yes|1)\b|critical\s+(?:alert|finding|failure|outage|warning)\b)'
)
CRON_WARNING_RE = re.compile(
    r'(?i)\b(warning|watch items?|outdated|failed boot|failed service|config drift|needs action|recommended action|high warning|severity["\']?\s*[:=]\s*["\']?high)\b'
)

REDACTION_PATTERNS = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]+", re.I), "Bearer [REDACTED]"),
    (
        re.compile(
            r"(?i)\b(api[_ -]?key|token|secret|password|cookie|authorization)\b\s*[:=]\s*[^\s,;]+"
        ),
        lambda m: f"{m.group(1)}: [REDACTED]",
    ),
    (re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_\-.]+\.[A-Za-z0-9_\-.]+"), "[REDACTED_JWT]"),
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
    text = redact(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[: limit - 1].rstrip() + "…" if limit and len(text) > limit else text


def slugify(text: str) -> str:
    text = text.lower().replace("_", "-").replace("/", "-")
    text = re.sub(r"[^a-z0-9.-]+", "-", text).strip("-")
    return text if text not in ("", ".", "..") else "note"


def fm_value(value):
    return json.dumps(value, ensure_ascii=False)


def write_note(
    rel_path: str,
    title: str,
    note_type: str,
    tags: list[str],
    sources: list[str],
    body: str,
    confidence: str = "medium",
    source_profile: str | None = None,
    source_agent_role: str | None = None,
    extra_frontmatter: dict | None = None,
    *,
    source_date: str | None = None,
) -> Path:
    path = VAULT_DIR / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    frontmatter_lines = [
        "---",
        f"title: {title}",
        f"created: {source_date or DATE_LABEL}",
        f"updated: {source_date or DATE_LABEL}",
        f"type: {note_type}",
        f"tags: {fm_value(tags)}",
        f"sources: {fm_value(sources)}",
    ]
    if source_profile:
        frontmatter_lines.append(f"source_profile: {source_profile}")
    if source_agent_role:
        frontmatter_lines.append(f"source_agent_role: {source_agent_role}")
    if extra_frontmatter:
        for key, value in extra_frontmatter.items():
            frontmatter_lines.append(f"{key}: {fm_value(value)}")
    frontmatter_lines.extend([f"confidence: {confidence}", "---", ""])
    content = "\n".join(frontmatter_lines) + f"\n{body.strip()}\n"
    path.write_text(redact(content), encoding="utf-8")
    return path


def read_safe(path: Path) -> str:
    return redact(path.read_text(encoding="utf-8", errors="replace")) if path.exists() else ""


def _table_escape(value: str) -> str:
    return clean(value, 220).replace("|", "\\|").replace("\n", " ")


def _cron_field(pattern: str, text: str) -> str:
    match = re.search(pattern, text, re.MULTILINE)
    return clean(match.group(1), 220) if match else ""


def _cron_run_time(path: Path, text: str) -> tuple[str, str]:
    run_time = _cron_field(r"^\*\*Run Time:\*\*\s*(.+)$", text)
    if run_time:
        try:
            dt = datetime.strptime(run_time[:19], "%Y-%m-%d %H:%M:%S")
            return dt.date().isoformat(), dt.strftime("%H:%M")
        except ValueError:
            pass
    match = re.search(r"(\d{4}-\d{2}-\d{2})_(\d{2})-(\d{2})-", path.name)
    if match:
        return match.group(1), f"{match.group(2)}:{match.group(3)}"
    legacy = re.search(r"_(\d{8})_(\d{6})", path.name)
    if legacy:
        raw_day, raw_time = legacy.groups()
        return f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:]}", f"{raw_time[:2]}:{raw_time[2:4]}"
    return DATE_LABEL, "unknown"


def _cron_status(text: str) -> str:
    if CRON_ERROR_RE.search(text):
        return "error"
    if CRON_CRITICAL_RE.search(text):
        return "critical"
    if CRON_WARNING_RE.search(text):
        return "warning"
    return "ok"


PROMPT_FRAME = re.compile(r"^\*\*Prompt Characters:\*\* (\d+)\n## Prompt\n\n", re.M)
RESPONSE_FRAME = re.compile(r"^\*\*Response Characters:\*\* (\d+)\n## Response\n\n", re.M)
RUN_HEADING = re.compile(r"^## (Prompt|Script Output|Response|Error)\s*$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def markdown_lines(text):
    """Yield structural lines outside fenced examples."""
    fence = ""
    offset = 0
    for line in text.splitlines(keepends=True):
        marker = FENCE.match(line.rstrip("\n"))
        if fence:
            if (
                marker
                and marker[1][0] == fence[0]
                and len(marker[1]) >= len(fence)
                and not marker[2].strip()
            ):
                fence = ""
        elif marker:
            fence = marker[1]
        else:
            yield offset, line.rstrip("\n")
        offset += len(line)


def cron_sections(text):
    prompt_frame = PROMPT_FRAME.search(text)
    if prompt_frame:
        prompt_end = prompt_frame.end() + int(prompt_frame[1])
        response = RESPONSE_FRAME.search(text, prompt_end)
        if (
            response
            and response.end() + int(response[1]) <= len(text)
            and not text[response.end() + int(response[1]) :].strip()
        ):
            return (
                text[: prompt_frame.start()],
                text[prompt_frame.end() : prompt_end],
                text[prompt_end : response.start()]
                .strip()
                .removeprefix("## Script Output")
                .strip(),
                text[response.end() :],
            )
    markers = [
        (offset, line) for offset, line in markdown_lines(text) if RUN_HEADING.fullmatch(line)
    ]
    if not markers or markers[0][1] not in ("## Prompt", "## Script Output"):
        header = re.match(
            r"^# Cron Job:[^\n]*\n(?:\s*\*\*(?:Job ID|Run Time|Schedule|Mode|Status):\*\*[^\n]*\n)*",
            text,
        )
        return (header[0], "", "", text[header.end() :]) if header else ("", "", "", text)
    sections = {"## Prompt": "", "## Script Output": "", "## Response": "", "## Error": ""}
    for index, (start, label) in enumerate(markers):
        end = markers[index + 1][0] if index + 1 < len(markers) else len(text)
        sections[label] += text[start + len(label) : end]
    error = sections["## Error"].strip()
    result = sections["## Response"]
    if error:
        result += "\n\n## Error\n\n" + error
    return text[: markers[0][0]], sections["## Prompt"], sections["## Script Output"], result


def cron_run_branch(job):
    if re.search(
        r"\b(?:VPS|host|server)\b.*\bhealth\b|\bhealth\b.*\b(?:VPS|host|server)\b", job, re.I
    ):
        return "health"
    if re.search(r"\bbackups?\b", job, re.I):
        return "backups"
    if re.match(r"^Morning Executive Brief\b", job, re.I):
        return "briefs"
    return "runs"


def cron_note_body(day, run):
    header, prompt, script, result = run.get("sections") or cron_sections(run["output"])
    header = re.sub(r"^# Cron Job:[^\n]*\n", "", header).strip()
    body = [
        f"**{run['status'].upper()}** · Agent {run['source_profile']} · [[cron-archives/{day}|Daily run index]]"
    ]
    result = result.strip()
    if result:
        body.append(result)
    for label, value in [
        ("Run record", header),
        ("Script output", script),
        ("Recorded prompt", prompt),
    ]:
        if value.strip():
            fence = "`" * max(
                3, 1 + max((len(match[0]) for match in re.finditer(r"`+", value)), default=0)
            )
            body.append(
                f"<details>\n<summary>{label}</summary>\n\n{fence}text\n{value.strip()}\n{fence}\n\n</details>"
            )
    return "\n\n".join(body)


def _load_cron_outputs() -> dict[str, list[dict]]:
    by_day: dict[str, list[dict]] = defaultdict(list)
    archives = PROJECT_ROOT / "archive/cron-output"
    directories = iter_profile_cron_output_dirs() + [
        (profile, archives / profile) for profile in ("default", "cron", "researcher")
    ]
    included = set()
    for source_profile, base in directories:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in {".md", ".txt"}:
                continue
            if path.is_symlink():
                continue
            rel_source = path.relative_to(base).as_posix()
            key = (source_profile, rel_source)
            if key in included:
                continue
            raw = path.read_text(encoding="utf-8", errors="replace")
            text = redact(raw)
            if "# Cron Job:" not in text and "**Job ID:**" not in text:
                continue
            day, time_label = _cron_run_time(path, text)
            included.add(key)
            by_day[day].append(
                {
                    "time": time_label,
                    "job": _cron_field(r"^# Cron Job:\s*(.+)$", text) or path.parent.name,
                    "job_id": _cron_field(r"^\*\*Job ID:\*\*\s*(.+)$", text) or path.parent.name,
                    "status": "error" if "(FAILED)" in text.splitlines()[0] else _cron_status(text),
                    "source_profile": source_profile,
                    "source_agent_role": profile_role(source_profile),
                    "source": rel_source,
                    "output": text,
                    "sections": tuple(redact(part) for part in cron_sections(raw)),
                }
            )
    for runs in by_day.values():
        runs.sort(key=lambda r: (r["time"], r["source_profile"]))
    return by_day


def retained_cron_index():
    """Retain links and metadata after native cron retention rotates an output."""
    by_day = defaultdict(dict)
    for path in (VAULT_DIR / "cron-archives").glob("**/20??-??-??/*.md"):
        if path.is_symlink():
            continue
        relative = path.relative_to(VAULT_DIR).with_suffix("")
        metadata, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        title = str(metadata.get("title", ""))
        status = metadata.get("run_status")
        day = path.parent.name
        match = re.fullmatch(r"(.+) — " + re.escape(day) + r" (\d\d:\d\d|unknown) PHT", title)
        if status in ("ok", "warning", "critical", "error") and match:
            by_day[day][relative.as_posix()] = {
                "job": match[1],
                "time": match[2],
                "status": status,
                "source_profile": metadata.get("source_profile", "default"),
                "source_agent_role": metadata.get("source_agent_role", "operator"),
            }
    return by_day


def write_cron_archives() -> list[Path]:
    by_day = retained_cron_index()
    written: list[Path] = []
    job_indexes = {}
    for day, runs in _load_cron_outputs().items():
        for run in runs:
            branch = cron_run_branch(run["job"])
            filename = slugify(run["source_profile"] + "-" + run["source"].rsplit(".", 1)[0])
            destination = f"cron-archives/{branch}"
            if branch == "runs":
                title = run["job"].removesuffix(" (FAILED)")
                destination += "/" + slugify(title)
                job_indexes[destination] = title
            ident = f"{destination}/{day}/{filename}"
            written.append(
                write_note(
                    ident + ".md",
                    f"{run['job']} — {day} {run['time']} PHT",
                    "cron-archive",
                    ["cron-archive", "operations", branch],
                    [run["source"]],
                    cron_note_body(day, run),
                    source_profile=run["source_profile"],
                    source_agent_role=run["source_agent_role"],
                    source_date=day,
                    extra_frontmatter={
                        "job_id": run.get("job_id", ""),
                        "run_status": run["status"],
                    },
                )
            )
            by_day[day][ident] = run
    for day, runs in sorted(by_day.items()):
        counts = Counter(run["status"] for run in runs.values())
        body = [
            f"# Cron Run Archive — {day}",
            "",
            f"{len(runs)} runs · OK {counts['ok']} · Warning {counts['warning']} · Critical {counts['critical']} · Error {counts['error']}",
            "",
            "Related: [[standards/wiki-writing]]",
            "",
        ]
        for ident, run in sorted(
            runs.items(), key=lambda pair: (pair[1]["time"], pair[0]), reverse=True
        ):
            label = run["job"].replace("[", "(").replace("]", ")").replace("|", "/")
            body.append(f"- {run['time']} · {run['status'].upper()} · [[{ident}|{label}]]")
        written.append(
            write_note(
                f"cron-archives/{day}.md",
                f"Cron Run Archive - {day}",
                "cron-archive",
                ["cron-archive", "cron", "operations", "reference"],
                [str(path) for _, path in iter_profile_cron_output_dirs() if path.exists()],
                "\n".join(body),
                confidence="medium",
                extra_frontmatter={
                    "source_profiles": sorted({run["source_profile"] for run in runs.values()}),
                    "source_agent_roles": sorted(
                        {run["source_agent_role"] for run in runs.values()}
                    ),
                },
                source_date=day,
            )
        )
    for destination, title in sorted(job_indexes.items()):
        written.append(
            write_note(
                destination + "/index.md",
                title,
                "document",
                ["cron-job"],
                [],
                "Browse the dated runs in this job’s space. Each run records its result and links to the daily run index.",
                source_date=min(by_day),
            )
        )
    return written


def write_service_inventory() -> list[Path]:
    source = INPUT / "services.yaml"
    services = yaml.safe_load(source.read_text(encoding="utf-8"))
    root = "documents/vps1-services"
    written = []
    directory = [
        "Services observed on VPS1. Open a service for its responsibilities, operational checks and dependencies.",
        "",
    ]
    for key, service in sorted(services.items(), key=lambda item: item[1]["name"].casefold()):
        if not re.fullmatch(r"[a-z0-9-]+", key):
            raise ValueError("Invalid service slug")
        name = service["name"]
        ident = f"{root}/{key}/overview"
        directory.append(f"- [[{ident}|{name}]] — {service['role']}")
        related = " · ".join(
            f"[[{root}/{dep}/overview|{services[dep]['name']}]]" for dep in service["related"]
        )
        body = f"""{service["role"]}

## Deployment evidence

{service["evidence"]}.

## Operational checks

{service["check"]}

## Related services

{related}

[[{root}/index|VPS1 service inventory]]
"""
        written.append(
            write_note(
                ident + ".md",
                name,
                "document",
                ["vps1", "service", key],
                [source.name],
                body,
                confidence="high",
                source_date=DATE_LABEL,
            )
        )
    written.append(
        write_note(
            root + "/index.md",
            "VPS1 Service Inventory",
            "document",
            ["vps1", "services"],
            [source.name],
            "\n".join(directory),
            confidence="high",
            source_date=DATE_LABEL,
        )
    )
    return written


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["sessions", "services", "cron"])
    choice = parser.parse_args().kind
    if choice == "sessions":
        from summarize_sessions import generate_session_notes

        result = generate_session_notes()
    elif choice == "services":
        result = write_service_inventory()
    else:
        result = write_cron_archives()
    print("Generated", len(result), "notes")
