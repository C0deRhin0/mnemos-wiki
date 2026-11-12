"""Single-purpose writes and live listings for canonical Wiki tasks."""

import settings
import hashlib
from urllib.parse import urlencode

from build_export import SECRET
from space_tree import note_in_trash, space_in_trash
from wiki_standards import TODO_SPACE, todo_fields, todo_markdown


def todo_url(ident):
    return settings.ORIGIN + "/?" + urlencode({"id": ident})


def create_todo(editor, title, description, initiated=None):
    markdown = todo_markdown(title, description, initiated)
    if SECRET.search(markdown):
        raise ValueError("Credential-like text is not allowed in a task note.")
    note_id = hashlib.sha256(("mnemos/wiki/todo/1\0" + markdown).encode()).hexdigest()[:32]
    ident = "owner:" + note_id
    with editor.owner_mutation_lock():
        state = editor.workspaces.read()
        tree = editor.workspaces.catalog(state)
        present = (editor.vault / "owner" / (note_id + ".md")).is_file()
        if note_in_trash(ident, tree):
            raise ValueError("That task is in Wiki Trash. Restore it to reuse the same item.")
        if present:
            if state["assignments"].get(ident) != TODO_SPACE:
                raise ValueError("The task ID belongs to a note outside To Do.")
            result = editor.notes.get(note_id)
        else:
            result = editor.workspaces.create_note(
                editor.notes, markdown, TODO_SPACE, create_id=note_id
            )
    return {
        "state": "saved",
        "document_id": "owner/" + note_id,
        "url": todo_url(ident),
        "revision": result["revision"],
        "space_id": TODO_SPACE,
        "duplicate": present,
        "initiated": todo_fields(markdown)["initiated"],
    }


def list_todos(editor):
    from owner_store import Invalid

    with editor.owner_mutation_lock():
        state = editor.workspaces.read()
        tree = editor.workspaces.catalog(state)
        items = []
        if not space_in_trash(TODO_SPACE, tree):
            for ident, space in state["assignments"].items():
                if (
                    space != TODO_SPACE
                    or not ident.startswith("owner:")
                    or note_in_trash(ident, tree)
                ):
                    continue
                try:
                    note = editor.notes.get(ident[6:])
                except Invalid:
                    continue
                fields = todo_fields(note["markdown"])
                if fields:
                    items.append(
                        {**fields, "document_id": "owner/" + ident[6:], "url": todo_url(ident)}
                    )
    items.sort(key=lambda item: (item["initiated"], item["title"].casefold()), reverse=True)
    return {"space_id": TODO_SPACE, "items": items}
