"""Owner-edited Mnemos Wiki view for an authorized MCP gateway.

This resolver is never an authorization mechanism. Pass it only to the
read-only adapter, which checks explicit document grants before invoking it.
"""

from pathlib import Path, PurePosixPath


def make_effective_resolver(vault, read_effective_markdown):
    root = Path(vault)

    def resolve(note_id, source):
        p = PurePosixPath(note_id)
        if not p.parts or p.is_absolute() or any(x in (".", "..") for x in p.parts):
            raise ValueError("invalid note")
        target = Path(str(root.joinpath(*p.parts)) + ".md")
        return read_effective_markdown(target, root)

    return resolve


def make_space_resolver(workspaces, owner_notes=None):
    """Resolve organization only for a document already authorized by the adapter."""

    def resolve(note_id):
        p = PurePosixPath(note_id)
        if not p.parts or p.is_absolute() or any(x in (".", "..") for x in p.parts):
            raise ValueError("invalid note")
        from space_tree import location, breadcrumb

        state = workspaces.catalog()
        ident = location(note_id, state)
        result = {"space_id": ident, "space_name": breadcrumb(ident, state)}
        if note_id.startswith("owner/") and owner_notes is not None:
            created = owner_notes.get(note_id[6:]).get("created_at")
            if created:
                result["created_at"] = created
        return result

    return resolve
