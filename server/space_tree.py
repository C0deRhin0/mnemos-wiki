"""One logical location for each Wiki note, independent of its producing service."""

import hashlib
import re
import sqlite3
from contextlib import closing

ROOTS = {
    "charter": "Charter",
    "home": "HOME",
    "personal": "Personal",
    "work": "Work",
    "horizon": "Horizon",
    "vps": "VPS",
    "generated": "Generated",
}
BRANCHES = {
    "work": {
        "activity": "Activity",
        "master": "Master",
        "proposals": "Proposals",
        "gaps": "Gaps",
        "books": "Books",
        "osint": "OSINT",
        "roadmap": "Roadmap",
    },
    "work/activity": {"daily": "Daily", "biweekly": "Biweekly"},
    "work/activity/daily": {"date-to-confirm": "Dates to confirm"},
    "horizon": {
        "projects": "Projects",
        "research": "Research",
        "queries": "Questions",
        "choices": "Design rationale",
        "reference": "Reference",
        "todo": "To Do",
        "standards": "Standards",
    },
    "horizon/research": {
        "radar": "AI Research Radar",
        "studies": "Studies",
        "reference": "Reference and checklists",
    },
    "horizon/projects": {"idea": "Idea", "ongoing": "Ongoing", "maintaining": "Maintaining"},
    "generated": {
        "memory": "Memory",
        "config": "Configuration",
        "profiles": "Profiles",
        "guides": "Guides",
    },
    "generated/guides": {
        "agent-workflows": "Agent workflows",
        "telegram": "Telegram and session continuity",
        "coding": "Coding and repositories",
        "profile-guides": "Profile guides",
    },
    "vps": {"vps1": "VPS1"},
    "vps/vps1": {
        "config": "Configuration",
        "operations": "Operations",
        "activity": "Scheduled activity",
        "health": "Health Checks",
        "backups": "Backups",
        "services": "Services",
    },
    "vps/vps1/activity": {
        "daily": "Daily archives",
        "briefs": "Morning Executive Brief",
        "runs": "Other job runs",
    },
    "vps/vps1/backups": {"guides": "Guides"},
}
VISIBLE_EMPTY = (
    frozenset({"horizon/todo", "horizon/standards"})
    | frozenset("work/" + key for key in BRANCHES["work"])
    | frozenset("horizon/projects/" + key for key in BRANCHES["horizon/projects"])
    | frozenset("horizon/research/" + key for key in BRANCHES["horizon/research"])
)
ICONS = frozenset(
    {
        "document",
        "folder",
        "book",
        "research",
        "clock",
        "calendar",
        "dashboard",
        "server",
        "network",
        "shield",
        "backup",
        "code",
        "image",
        "star",
        "compass",
        "briefcase",
        "house",
    }
)
PROJECT_BRANCHES = {
    "documents": "Documents",
    "blueprints": "Blueprints",
    "research": "Research",
    "questions": "Questions",
    "choices": "Design rationale",
}
RESEARCH = "horizon/research"
RADAR_WEEK = re.compile(r"research/(20[0-9]{2})-([0-9]{2})-ai-research-radar")
PROJECTS = "horizon/projects"
PROJECT_STATES = BRANCHES[PROJECTS]
PROJECT_BUCKETS = {PROJECTS + "/" + status: status for status in PROJECT_STATES}
PROJECT_TRANSITIONS = {"idea": {"ongoing"}, "ongoing": {"maintaining"}, "maintaining": {"ongoing"}}
IDEA = re.compile(r"projects/idea-inbox/(?:archive/)?(IDEA-\d+)$")
BLUEPRINT = re.compile(r"projects/blueprints/([\w-]+)$")
ARTIFACT = re.compile(r"^- Blueprint: `[^\n`]*/([\w-]+)\.md`$", re.M)
SERVICE_DOCUMENT = re.compile(r"documents/(vps\d+)-services/([a-z0-9-]+)(?:/([a-z0-9-]+))?/[^/]+$")
JOB_INDEX = re.compile(r"cron-archives/runs/([a-z0-9.-]+)/index")
CHARTER_ID = hashlib.sha256(b"mnemos-example-charter").hexdigest()[:32]
CHARTER_INTENT = re.compile(
    r"\b(?:living charter|mnemos(?:['’]s)? charter|founding vision|master vision|mnemos vision)\b",
    re.I,
)


def is_charter(ident):
    return ident in ("owner/" + CHARTER_ID, "owner:" + CHARTER_ID)


def retrieval_scope(ident, *, query="", selected=(), anchor=None):
    """Require an explicit reference before including the charter in a retrieval packet."""
    if not is_charter(ident) or "charter" in selected or bool(anchor and is_charter(anchor)):
        return True
    words = set(re.findall(r"[a-z]+", query.casefold()))
    return (
        query.strip().casefold() == "charter"
        or bool(CHARTER_INTENT.search(query.replace("_", " ")))
        or "mnemos" in words
        and bool(words & {"vision", "charter", "purpose", "principles", "rationale"})
    )


def web_id(ident):
    if ident.startswith(("owner:", "generated:")):
        return ident
    return "owner:" + ident[6:] if ident.startswith("owner/") else "generated:" + ident


def note_lock(ident, state):
    if protected(ident):
        return "system"
    return "owner" if state.get("note_locks", {}).get(web_id(ident)) else ""


def space_in_trash(ident, state):
    return any(key in state.get("space_trash", {}) for key in ancestor_ids(ident, state))


def note_in_trash(ident, state):
    return space_in_trash(location(ident, state), state)


def note_icon(ident, state):
    explicit = state.get("icons", {}).get(web_id(ident))
    if explicit:
        return explicit
    path = original(web_id(ident))
    if path.startswith("research/"):
        return "research"
    if path.startswith("cron-archives/"):
        return "clock"
    return "document"


def legacy_guide_section(ident):
    return ident.removeprefix("generated:").startswith(
        "_sections/documents/generated-usage-guides/"
    )


def catalog_document(ident):
    return ident.startswith("projects/") or bool(
        SERVICE_DOCUMENT.fullmatch(ident) or JOB_INDEX.fullmatch(ident)
    )


def original(ident):
    path = ident.removeprefix("generated:")
    if path.startswith("_sections/"):
        return path[len("_sections/") :].rsplit("/", 1)[0]
    return path


def canonical_target(ident):
    path = original(ident)
    if IDEA.fullmatch(path) or (BLUEPRINT.fullmatch(path) and not path.endswith("/index")):
        return path
    return None


def protected(ident):
    path = original(ident)
    return (
        path.startswith("memory/")
        or path
        in {
            "documents/generated-soul",
            "documents/generated-profiles",
            "documents/generated-memory-strategy",
            "decisions/generated-config-changelog",
        }
        or path.startswith(
            (
                "documents/generated-config",
                "documents/generated-profile",
                "documents/generated-soul",
            )
        )
    )


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def project_id(key):
    return "project-" + hashlib.sha256(key.encode()).hexdigest()[:20]


def project_rows(db):
    # Only project idea records carry the canonical association to their blueprint.
    where = (
        "id LIKE 'projects/%' OR id LIKE 'research/%' OR id GLOB 'documents/vps[0-9]*-services/*/overview' "
        "OR id GLOB 'cron-archives/runs/*/index'"
    )
    if "body" not in {row[1] for row in db.execute("PRAGMA table_info(notes)")}:
        return db.execute(f"SELECT id,title,'' FROM notes WHERE {where} ORDER BY id")
    return db.execute(f"""SELECT id,title,CASE WHEN id LIKE 'projects/idea-inbox/%' THEN body ELSE '' END
                          FROM notes WHERE {where} ORDER BY id""")


def catalog(state, rows=()):
    names = dict(ROOTS)
    parents = {}
    placements = {}
    aliases = {}
    projects = {}
    inferred_status = {}

    def branch(ident, name, parent):
        names[ident] = name
        parents[ident] = parent

    for parent, children in BRANCHES.items():
        for key, name in children.items():
            branch(parent + "/" + key, name, parent)

    manual_projects = {
        name.casefold(): ident
        for ident, name in state.get("spaces", {}).items()
        if state.get("parents", {}).get(ident) in {PROJECTS, *PROJECT_BUCKETS}
    }

    def project(key, title):
        ident = manual_projects.get(title.casefold(), project_id(key))
        branch(ident, title, PROJECTS)
        projects[ident] = True
        return ident

    for ident, name in state.get("project_names", {}).items():
        branch(ident, name, PROJECTS)
        projects[ident] = True
    records = []
    for path, title, body in rows:
        if path.startswith("projects/"):
            records.append((path, title, body))
            continue
        week = RADAR_WEEK.fullmatch(path)
        if week:
            year = f"{RESEARCH}/radar/{week[1]}"
            branch(year, week[1], RESEARCH + "/radar")
            branch(year + "/" + week[2], "Week " + week[2], year)
            continue
        job = JOB_INDEX.fullmatch(path)
        if job:
            parent = "vps/vps1/activity/runs"
            branch(parent + "/" + job[1], title, parent)
            continue
        service = SERVICE_DOCUMENT.fullmatch(path)
        if service and path.endswith("/overview") and not service[3]:
            host, key, _ = service.groups()
            host_id = "vps/" + host
            service_root = host_id + "/services"
            branch(host_id, host.upper(), "vps")
            branch(service_root, "Services", host_id)
            branch(service_root + "/" + key, title, service_root)
            branch(service_root + "/" + key + "/guides", "Guides", service_root + "/" + key)
    ids = {row[0] for row in records}
    for path, title, body in records:
        idea = IDEA.fullmatch(path)
        if not idea:
            continue
        key = idea[1]
        if "/archive/" in path and "projects/idea-inbox/" + key in ids:
            key += "-archive"
        title = re.sub(r"^IDEA-\d+\s*[—:-]\s*", "", title)
        ident = project(key, title)
        status = re.search(
            r'(?im)^[- ]*(?:\*\*)?status(?:\*\*)?\s*:\s*[\*"\` ]*([a-z-]+)', body or ""
        )
        value = status[1].casefold() if status else ""
        if value == "archived" and re.search(
            r"Project marked as completed in the source notes\.|Completed project archived\.|Status changed from [a-z-]+ to completed\.",
            body or "",
            re.I,
        ):
            value = "completed"
        inferred_status[ident] = {
            "active": "ongoing",
            "ongoing": "ongoing",
            "completed": "maintaining",
            "finished": "maintaining",
            "done": "maintaining",
            "maintaining": "maintaining",
        }.get(value, "idea")
        placements[path] = ident
        aliases[slug(title)] = ident
        match = ARTIFACT.search(body or "")
        if match:
            aliases[match[1]] = ident

    # Retained aliases must participate in generated-document placement after
    # the former Idea Inbox records and their blueprint mirrors are retired.
    for key, ident in state.get("project_name_aliases", {}).items():
        if ident in projects:
            aliases.setdefault(key, ident)

    for path, title, _ in records:
        parts = path.split("/")
        if parts[1] == "idea-inbox" or parts[-1] == "index":
            continue
        bp = parts[1] == "blueprints"
        key = parts[2] if bp and len(parts) > 2 else parts[1]
        ident = aliases.get(key)
        if not ident:
            name = re.sub(r"\s+Blueprint$", "", title, flags=re.I) if bp else title
            if len(parts) > 2 and not bp:
                name = key.replace("-", " ").title()
            ident = project(key, name)
            aliases[key] = ident
        suffix = (
            "/blueprints"
            if bp
            else (
                "/" + parts[2]
                if len(parts) > 3 and parts[2] in PROJECT_BRANCHES
                else ("/documents" if len(parts) > 2 else "")
            )
        )
        placements[path] = ident + suffix

    for ident, name in state.get("spaces", {}).items():
        parent = state.get("parents", {}).get(ident)
        branch(ident, name, parent)
        if parent in {PROJECTS, *PROJECT_BUCKETS}:
            projects[ident] = True
            inferred_status[ident] = PROJECT_BUCKETS.get(parent, "ongoing")
    for ident in projects:
        for key, name in PROJECT_BRANCHES.items():
            branch(ident + "/" + key, name, ident)
    for ident, override in state.get("space_overrides", {}).items():
        if ident not in names:
            continue
        if "name" in override:
            names[ident] = override["name"]
        if "parent" in override:
            parents[ident] = override["parent"]
    statuses = {}
    for ident in projects:
        if parents.get(ident) not in {PROJECTS, *PROJECT_BUCKETS}:
            continue
        status = state.get("project_statuses", {}).get(ident, inferred_status.get(ident, "ongoing"))
        if status not in PROJECT_STATES:
            status = "ongoing"
        statuses[ident] = status
        parents[ident] = PROJECTS + "/" + status
    for key, ident in state.get("project_name_aliases", {}).items():
        if ident in statuses:
            aliases.setdefault(key, ident)
    return {
        **state,
        "names": names,
        "parents": parents,
        "placements": placements,
        "project_aliases": aliases,
        "effective_project_statuses": statuses,
    }


def load_catalog(state, index):
    if not index.is_file():
        return catalog(state)
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return catalog(state, project_rows(db))


def ancestor_ids(ident, state):
    seen = set()
    while ident and ident not in seen:
        yield ident
        seen.add(ident)
        ident = state.get("parents", {}).get(ident)


def breadcrumb(ident, state):
    return " / ".join(
        reversed(
            [state["names"][key] for key in ancestor_ids(ident, state) if key in state["names"]]
        )
    )


def location(ident, state):
    web = web_id(ident)
    if is_charter(web):
        return "charter"
    assigned = state.get("assignments", {}).get(web)
    if assigned:
        return assigned
    if web.startswith("owner:"):
        return "personal"
    path = original(web)
    if path == "index":
        return "horizon"
    if path.startswith("cron-archives/health/"):
        return "vps/vps1/health"
    inherited = state.get("assignments", {}).get("generated:" + path)
    if inherited:
        return inherited
    placements = state.get("placements", {})
    if path in placements:
        return placements[path]
    group, _, name = path.partition("/")
    service = SERVICE_DOCUMENT.fullmatch(path)
    if service:
        target = f"vps/{service[1]}/services/{service[2]}"
        return target + "/guides" if service[3] == "guides" else target
    index = re.fullmatch(r"documents/(vps\d+)-services/index", path)
    if index:
        return f"vps/{index[1]}/services"
    if name.startswith("wiki-guides/"):
        target = name.removeprefix("wiki-guides/").rsplit("/", 1)[0]
        if target in state.get("names", {}):
            return target
    if group == "standards":
        return "horizon/standards"
    if group == "documents" and name.startswith(
        ("vps-backup-", "vps1-backup-", "generated-backup-")
    ):
        return "vps/vps1/backups"
    if group == "cron-archives":
        branch, _, rest = name.partition("/")
        if branch == "backups":
            return "vps/vps1/backups"
        if branch == "briefs":
            return "vps/vps1/activity/briefs"
        if branch == "runs":
            parent = "vps/vps1/activity/runs"
            target = parent + "/" + rest.split("/", 1)[0]
            return target if target in state.get("names", {}) else parent
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", name):
            return "vps/vps1/activity/daily"
    if group == "research":
        week = RADAR_WEEK.fullmatch(path)
        if week:
            target = f"{RESEARCH}/radar/{week[1]}/{week[2]}"
            return target if target in state.get("names", {}) else RESEARCH + "/radar"
        if name == "ai-research-archive":
            return RESEARCH + "/radar"
    if group in ("documents", "research", "queries", "decisions"):
        # Exact slug boundaries keep similar project names distinct. Explicit assignments always win.
        matches = [
            (len(key), project)
            for key, project in state.get("project_aliases", {}).items()
            if key and "-" + key + "-" in "-" + name + "-"
        ]
        if matches and not protected(path):
            return (
                max(matches)[1]
                + "/"
                + {
                    "documents": "documents",
                    "research": "research",
                    "queries": "questions",
                    "decisions": "choices",
                }[group]
            )
    if path == "entities/generated":
        return "generated"
    if path == "entities/example-owner":
        return "personal"
    if group == "documents":
        wiki = state.get("project_aliases", {}).get("mnemos-wiki")
        if wiki and name.startswith("mnemos-operator-"):
            return wiki + "/documents"
        if (
            name == "vps-config-private-dns-handoff"
            and "vps/vps1/services/private-dns/guides" in state.get("names", {})
        ):
            return "vps/vps1/services/private-dns/guides"
        if name.startswith(("vps1-config", "vps-config")):
            return "vps/vps1/config"
        if name.startswith(("vps1-health", "vps-health")):
            return "vps/vps1/health"
        if "profile" in name and name.startswith("generated-"):
            return "generated/profiles"
        if protected(path):
            return "generated/config"
        if name.startswith("generated-"):
            return "generated/guides"
        if name.startswith(("mnemos-operator", "operator-todo")):
            return "vps/vps1/operations"
    if group == "decisions" and protected(path):
        return "generated/config"
    return {
        "sessions": "generated",
        "memory": "generated/memory",
        "cron-archives": "vps/vps1/activity",
        "projects": PROJECTS,
        "research": RESEARCH + "/studies",
        "queries": "horizon/queries",
        "decisions": "horizon/choices",
    }.get(group, "horizon/reference")


def graph_spaces(nodes, links, state):
    if "index" in nodes:
        nodes["index"].update(label="Mnemos", workspace=None, summary="Browse Wiki spaces.")
    else:
        nodes["index"] = {
            "id": "index",
            "label": "Mnemos",
            "type": "index",
            "synthetic": True,
            "url": "/",
            "path": "",
            "tags": [],
            "workspace": None,
        }
    links[:] = [edge for edge in links if "index" not in (edge["source"], edge["target"])]
    populated = {
        parent
        for node in nodes.values()
        if node["type"] not in ("space", "attachment")
        for parent in ancestor_ids(node.get("workspace"), state)
    }
    populated.update(
        parent
        for ident in state.get("spaces", {})
        if not space_in_trash(ident, state)
        for parent in ancestor_ids(ident, state)
    )
    for ident, name in state["names"].items():
        if space_in_trash(ident, state):
            continue
        parent = state["parents"].get(ident)
        if parent and ident not in populated and ident not in VISIBLE_EMPTY:
            continue
        key = "space/" + ident
        nodes[key] = {
            "id": key,
            "label": name,
            "type": "space",
            "workspace": ident,
            "parent": parent,
            "path": breadcrumb(ident, state),
            "summary": "",
            "url": "/?space=" + ident,
            "tags": [],
            "icon": state.get("icons", {}).get(ident, "folder"),
        }
        links.append(
            {"source": "space/" + parent if parent else "index", "target": key, "kind": "space"}
        )
    for ident, node in nodes.items():
        if (
            ident != "index"
            and node["type"] not in ("space", "attachment")
            and node.get("workspace") in state["names"]
        ):
            links.append({"source": "space/" + node["workspace"], "target": ident, "kind": "space"})
