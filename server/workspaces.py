"""Explicit, durable Wiki spaces and note assignments, independent of generators."""

import json, os, re, secrets, fcntl, functools
from pathlib import Path
from owner_store import Invalid
from note_identity import CATEGORIES
from space_tree import (
    load_catalog,
    breadcrumb,
    ancestor_ids,
    slug,
    PROJECTS,
    PROJECT_BUCKETS,
    PROJECT_STATES,
    PROJECT_TRANSITIONS,
    VISIBLE_EMPTY,
    ICONS,
    note_lock,
    note_in_trash,
    space_in_trash,
    location,
    is_charter,
)

SPACE_ID = re.compile(r"[a-f0-9]{32}\Z")


def serialized(fn):
    @functools.wraps(fn)
    def wrapped(self, *args, **kwargs):
        root = self.path.parent
        if root.is_symlink() or not root.is_dir():
            raise Invalid("organization unavailable")
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            return fn(self, *args, **kwargs)
        finally:
            os.close(fd)

    return wrapped


class Workspaces:
    def __init__(self, runtime):
        self.path = Path(runtime) / "editor-organization" / "spaces.json"

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                data = f.read(2_000_001)
        except FileNotFoundError:
            return {"spaces": {}, "assignments": {}}
        if len(data) > 2_000_000:
            raise Invalid("organization unavailable")
        try:
            state = json.loads(data)
        except (ValueError, UnicodeError):
            raise Invalid("organization unavailable") from None
        if (
            not isinstance(state, dict)
            or not isinstance(state.get("spaces"), dict)
            or not isinstance(state.get("assignments"), dict)
        ):
            raise Invalid("organization unavailable")
        return state

    def catalog(self, state=None):
        return load_catalog(
            self.read() if state is None else state,
            self.path.parents[2] / "site-data/wiki-search.sqlite",
        )

    def retain_project(self, state, space, tree):
        from space_tree import ancestor_ids

        for parent in ancestor_ids(space, tree):
            if parent in tree["effective_project_statuses"] and parent not in state["spaces"]:
                state.setdefault("project_names", {})[parent] = tree["names"][parent]

    def write(self, state):
        root = self.path.parent
        if root.is_symlink() or not root.is_dir():
            raise Invalid("organization unavailable")
        tmp = root / (".tmp-" + secrets.token_hex(16))
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o640)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(state, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(fd)
            os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)

    @serialized
    def create(self, name, parent=None):
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 60
            or any(ord(c) < 32 for c in name)
        ):
            raise Invalid("invalid space name")
        name = name.strip()
        state = self.read()
        tree = self.catalog(state)
        if parent is not None and (
            not isinstance(parent, str)
            or parent not in tree["names"]
            or space_in_trash(parent, tree)
        ):
            raise Invalid("Unknown parent space")
        if name.casefold() in {"generated", "my notes"} or any(
            tree["parents"].get(k) == parent and v.casefold() == name.casefold()
            for k, v in tree["names"].items()
        ):
            raise Invalid("space already exists or limit reached")
        if parent in {PROJECTS, *PROJECT_BUCKETS}:
            if any(
                tree["names"][project].casefold() == name.casefold()
                for project in tree["effective_project_statuses"]
            ):
                raise Invalid("A project already has this name.")
            if parent == PROJECTS:
                parent = PROJECTS + "/idea"
        ident = secrets.token_hex(16)
        state["spaces"][ident] = name
        state.setdefault("parents", {})[ident] = parent
        self.retain_project(state, parent, tree)
        self.write(state)
        return {"id": ident, "name": name, "parent": parent}

    def plan_project(self, state, name, status, ident, new_id):
        if (
            not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 60
            or any(ord(c) < 32 for c in name)
        ):
            raise Invalid("Invalid project name.")
        if status not in PROJECT_STATES or not isinstance(ident, str):
            raise Invalid(
                "Choose idea, ongoing or maintaining and an optional existing project ID."
            )
        name = name.strip()
        tree = self.catalog(state)
        statuses = tree["effective_project_statuses"]
        name_key = slug(name) or name.casefold()
        matches = {
            key
            for key in statuses
            if (slug(tree["names"][key]) or tree["names"][key].casefold()) == name_key
        }
        alias = tree["project_aliases"].get(name_key)
        if alias in statuses:
            matches.add(alias)
        if ident and (ident not in statuses or (matches - {ident})):
            raise Invalid("The project ID and title do not identify the same project.")
        if not ident and len(matches) > 1:
            raise Invalid("Several projects match. Choose the project by ID.")
        ident = ident or next(iter(matches), new_id)
        current = statuses.get(ident)
        if current is not None:
            if space_in_trash(ident, tree):
                raise Invalid("Restore the project from Trash before ingesting.")
            if (
                status != current
                and status not in PROJECT_TRANSITIONS[current]
                and (current, status) != ("idea", "maintaining")
            ):
                raise Invalid("This project status transition is unavailable.")
            name = tree["names"][ident]
            self.retain_project(state, ident, tree)
        else:
            parent = PROJECTS + "/" + status
            if ident in tree["names"] or name.casefold() in {"generated", "my notes"}:
                raise Invalid("Project name or ID is unavailable.")
            state["spaces"][ident] = name
            state.setdefault("parents", {})[ident] = parent
        state.setdefault("project_statuses", {})[ident] = status
        return {
            "id": ident,
            "name": name,
            "status": status,
            "previous_status": current,
            "path": breadcrumb(ident, self.catalog(state)),
        }

    @serialized
    def apply_project(self, plan):
        state = self.read()
        tree = self.catalog(state)
        ident = plan["id"]
        existing = ident in tree["effective_project_statuses"]
        updated = self.plan_project(
            state, plan["name"], plan["status"], ident if existing else "", ident
        )
        already_applied = (
            updated["previous_status"] == plan["status"]
            and {**updated, "previous_status": plan["previous_status"]} == plan
        )
        if updated != plan and not already_applied:
            raise Invalid("Project changed since preview. Review again.")
        if not already_applied:
            self.write(state)

    @serialized
    def bind_project_note(self, project, role, document):
        state = self.read()
        roles = state.setdefault("project_note_roles", {}).setdefault(project, {})
        if roles.get(role) != document:
            roles[role] = document
            self.write(state)

    @serialized
    def assign(self, note, space):
        if (
            not isinstance(note, str)
            or len(note) > 512
            or not note.startswith(("owner:", "generated:"))
        ):
            raise Invalid("invalid note")
        state = self.read()
        tree = self.catalog(state)
        if note_lock(note, state) or note_in_trash(note, tree) or is_charter(note):
            raise Invalid("This note cannot be moved.")
        if space is not None and (
            not isinstance(space, str) or space not in tree["names"] or space_in_trash(space, tree)
        ):
            raise Invalid("unknown space")
        if space is None:
            state["assignments"].pop(note, None)
        else:
            self.retain_project(state, space, tree)
            state["assignments"][note] = space
        self.write(state)

    @serialized
    def rename(self, ident, name, expected_project_name=None):
        if (
            not isinstance(ident, str)
            or not isinstance(name, str)
            or not 1 <= len(name.strip()) <= 60
            or any(ord(c) < 32 for c in name)
        ):
            raise Invalid("invalid space")
        state = self.read()
        name = name.strip()
        tree = self.catalog(state)
        if (
            ident not in tree["names"]
            or ident in PROJECT_BUCKETS
            or space_in_trash(ident, tree)
            or name.casefold() in {"generated", "my notes"}
            or any(
                k != ident
                and tree["parents"].get(k) == tree["parents"].get(ident)
                and v.casefold() == name.casefold()
                for k, v in tree["names"].items()
            )
        ):
            raise Invalid("space unavailable or name already exists")
        project_status = tree["effective_project_statuses"].get(ident)
        current = tree["names"][ident]
        if expected_project_name is not None:
            if not project_status:
                raise Invalid("Choose an available project.")
            if current == name:
                return {
                    "id": ident,
                    "name": current,
                    "status": project_status,
                    "path": breadcrumb(ident, tree),
                }
            if current != expected_project_name:
                raise Invalid("The project name changed. Resolve it again before renaming.")
        if project_status:
            key = slug(name) or name.casefold()
            if (
                any(
                    k != ident and (slug(tree["names"][k]) or tree["names"][k].casefold()) == key
                    for k in tree["effective_project_statuses"]
                )
                or tree["project_aliases"].get(key, ident) != ident
            ):
                raise Invalid("A project already uses that name or alias.")
            previous = slug(current) or current.casefold()
            if previous != key:
                state.setdefault("project_name_aliases", {})[previous] = ident
        if ident in state["spaces"]:
            state["spaces"][ident] = name
        else:
            state.setdefault("space_overrides", {}).setdefault(ident, {})["name"] = name
        self.write(state)
        if expected_project_name is not None:
            return {
                "id": ident,
                "name": name,
                "status": project_status,
                "path": breadcrumb(ident, self.catalog(state)),
            }

    @serialized
    def set_project_status(self, ident, status, expected):
        if (
            not isinstance(ident, str)
            or not isinstance(status, str)
            or not isinstance(expected, str)
        ):
            raise Invalid("Invalid project status request.")
        state = self.read()
        tree = self.catalog(state)
        current = tree["effective_project_statuses"].get(ident)
        if current is None or space_in_trash(ident, tree):
            raise Invalid("Choose an available project.")
        if current == status:
            return {"id": ident, "status": current, "path": breadcrumb(ident, tree)}
        if current != expected or status not in PROJECT_TRANSITIONS[current]:
            raise Invalid(
                "Project status changed or this transition is unavailable. Refresh and review."
            )
        if any(
            item != ident
            and value == status
            and tree["names"][item].casefold() == tree["names"][ident].casefold()
            for item, value in tree["effective_project_statuses"].items()
        ):
            raise Invalid("A project with this name already exists at that status.")
        self.retain_project(state, ident, tree)
        state.setdefault("project_statuses", {})[ident] = status
        self.write(state)
        return {"id": ident, "status": status, "path": breadcrumb(ident, self.catalog(state))}

    @serialized
    def move_space(self, ident, parent):
        state = self.read()
        tree = self.catalog(state)
        if (
            not isinstance(ident, str)
            or ident not in tree["names"]
            or ident == "charter"
            or ident in PROJECT_BUCKETS
            or space_in_trash(ident, tree)
        ):
            raise Invalid("This space cannot be moved.")
        if parent is not None and (
            not isinstance(parent, str)
            or parent not in tree["names"]
            or space_in_trash(parent, tree)
            or ident in ancestor_ids(parent, tree)
        ):
            raise Invalid("Choose a destination outside this space.")
        if ident in tree["effective_project_statuses"] or parent in {PROJECTS, *PROJECT_BUCKETS}:
            raise Invalid("Use project status to move projects between lifecycle spaces.")
        if any(
            k != ident
            and tree["parents"].get(k) == parent
            and v.casefold() == tree["names"][ident].casefold()
            for k, v in tree["names"].items()
        ):
            raise Invalid("A space already has this name at the destination.")
        self.retain_project(state, ident, tree)
        self.retain_project(state, parent, tree)
        if ident in state["spaces"]:
            state.setdefault("parents", {})[ident] = parent
        else:
            state.setdefault("space_overrides", {}).setdefault(ident, {})["parent"] = parent
        self.write(state)

    @serialized
    def trash_space(self, ident, note_ids):
        state = self.read()
        tree = self.catalog(state)
        if (
            not isinstance(ident, str)
            or ident not in tree["names"]
            or ident == "charter"
            or ident in PROJECT_BUCKETS
            or space_in_trash(ident, tree)
        ):
            raise Invalid("This space cannot be moved to trash.")
        if any(
            note_lock(note, state) and ident in ancestor_ids(location(note, tree), tree)
            for note in note_ids
        ):
            raise Invalid("This space contains a locked note.")
        self.retain_project(state, ident, tree)
        state.setdefault("space_trash", {})[ident] = tree["names"][ident]
        self.write(state)

    @serialized
    def restore_space(self, ident):
        state = self.read()
        trash = state.get("space_trash", {})
        if not isinstance(ident, str) or ident not in trash:
            raise Invalid("Unknown space in trash.")
        tree = self.catalog(state)
        parent = tree["parents"].get(ident)
        if space_in_trash(parent, tree):
            raise Invalid("Restore the parent space first.")
        if any(
            k != ident
            and not space_in_trash(k, tree)
            and tree["parents"].get(k) == parent
            and v.casefold() == trash[ident].casefold()
            for k, v in tree["names"].items()
        ):
            raise Invalid("Rename the space using this name before restoring.")
        del trash[ident]
        self.write(state)

    @serialized
    def set_note_lock(self, ident, locked):
        if type(locked) is not bool or note_lock(ident, {}) == "system":
            raise Invalid("This lock cannot be changed.")
        state = self.read()
        locks = state.setdefault("note_locks", {})
        if locked:
            locks[ident] = True
        else:
            locks.pop(ident, None)
        self.write(state)

    @serialized
    def set_icon(self, ident, icon, target):
        state = self.read()
        tree = self.catalog(state)
        if (
            target not in ("note", "space")
            or not isinstance(ident, str)
            or (icon is not None and (not isinstance(icon, str) or icon not in ICONS))
        ):
            raise Invalid("Unknown icon or target.")
        if target == "space" and (ident not in tree["names"] or space_in_trash(ident, tree)):
            raise Invalid("Unknown space.")
        icons = state.setdefault("icons", {})
        if icon:
            icons[ident] = icon
        else:
            icons.pop(ident, None)
        self.write(state)

    @serialized
    def delete(self, ident):
        if not isinstance(ident, str) or not SPACE_ID.fullmatch(ident):
            raise Invalid("invalid space")
        state = self.read()
        if ident not in state["spaces"]:
            raise Invalid("space unavailable")
        tree = self.catalog(state)
        if space_in_trash(ident, tree):
            raise Invalid("Restore this space before deleting it.")
        from space_tree import ancestor_ids

        if (
            any(ident in ancestor_ids(k, tree) for k in state["assignments"].values())
            or ident in state.get("parents", {}).values()
        ):
            raise Invalid("Move the notes and subspaces before deleting this space.")
        state.get("parents", {}).pop(ident, None)
        state["spaces"].pop(ident)
        state.get("descriptions", {}).pop(ident, None)
        state["assignments"] = {k: v for k, v in state["assignments"].items() if v != ident}
        self.write(state)

    @serialized
    def create_note(self, store, content, space, *, create_id=None):
        state = self.read()
        tree = self.catalog(state)
        if not isinstance(space, str) or space not in tree["names"] or space_in_trash(space, tree):
            raise Invalid("unknown space")
        self.retain_project(state, space, tree)
        if create_id is not None:
            key = "owner:" + create_id
            if not SPACE_ID.fullmatch(create_id) or state["assignments"].get(key, space) != space:
                raise Invalid("invalid or conflicting reserved note ID")
            if (store.vault / "owner" / (create_id + ".md")).exists():
                raise Invalid("note already exists")
            # Reserve the classification before making the note visible to any reader.
            state["assignments"][key] = space
            self.write(state)
            return store.save(None, content, create_id=create_id)
        note = store.save(None, content)
        try:
            state["assignments"]["owner:" + note["id"]] = space
            self.write(state)
        except Exception:
            # A failed space write must not leave an unclassified note reported as saved.
            store.delete(note["id"], note["revision"])
            raise
        return note

    @serialized
    def describe(self, ident, description):
        if (
            not isinstance(ident, str)
            or not isinstance(description, str)
            or len(description) > 240
            or any(ord(c) < 32 for c in description)
        ):
            raise Invalid("Invalid space description.")
        state = self.read()
        if ident not in self.catalog(state)["names"]:
            raise Invalid("unknown space")
        state.setdefault("descriptions", {})[ident] = description.strip()
        self.write(state)

    @serialized
    def pin(self, ident, selected):
        if (
            not isinstance(ident, str)
            or len(ident) > 512
            or not ident.startswith(("owner:", "generated:"))
            or type(selected) is not bool
        ):
            raise Invalid("Invalid pin.")
        state = self.read()
        pins = state.setdefault("pinned", [])
        if selected and ident not in pins:
            if len(pins) >= 200:
                raise Invalid("Pin limit reached.")
            pins.append(ident)
        if not selected and ident in pins:
            pins.remove(ident)
        self.write(state)

    @serialized
    def set_labels(self, ident, aliases, tags, category=None):
        if (
            not isinstance(ident, str)
            or len(ident) > 512
            or not ident.startswith(("owner:", "generated:"))
        ):
            raise Invalid("Invalid note.")
        cleaned = {}
        for key, values in (("aliases", aliases), ("tags", tags)):
            if not isinstance(values, list) or len(values) > 16:
                raise Invalid("Use up to 16 " + key + ".")
            rows = {}
            for value in values:
                if (
                    not isinstance(value, str)
                    or not 1 <= len(value.strip()) <= 80
                    or any(ord(c) < 32 for c in value)
                ):
                    raise Invalid("Invalid " + key + ".")
                value = value.strip()
                rows.setdefault(value.casefold(), value)
            cleaned[key] = list(rows.values())
        state = self.read()
        labels = state.setdefault("labels", {})
        if category is None:
            category = labels.get(ident, {}).get("category", "")
        if category:
            if category not in CATEGORIES:
                raise Invalid("Unknown category")
            cleaned["category"] = category
        if any(cleaned.values()):
            labels[ident] = cleaned
        else:
            labels.pop(ident, None)
        self.write(state)

    def public(self, state=None):
        tree = state or self.catalog()
        order = {bucket: index for index, bucket in enumerate(PROJECT_BUCKETS)}
        paths = {ident: breadcrumb(ident, tree) for ident in tree["names"]}

        def sort_key(row):
            for ancestor in ancestor_ids(row["id"], tree):
                if ancestor in order:
                    return paths[PROJECTS].casefold(), 1, order[ancestor], row["path"].casefold()
            return row["path"].casefold(), 0, 0, ""

        return sorted(
            (
                {
                    "id": k,
                    "name": v,
                    "parent": tree["parents"].get(k),
                    "path": paths[k],
                    "custom": k in tree.get("spaces", {}),
                    "show_empty": k in VISIBLE_EMPTY or k in tree.get("spaces", {}),
                    "project_status": tree["effective_project_statuses"].get(k),
                    "icon": tree.get("icons", {}).get(k, "folder"),
                }
                for k, v in tree["names"].items()
                if not space_in_trash(k, tree)
            ),
            key=sort_key,
        )
