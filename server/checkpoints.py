"""Publish a selected conversation as one revisioned Wiki record under owner review."""

import json
import re

from intake import digest, turns
from continuity import checked_path, build, line, register_citations, source
from note_identity import CATEGORIES

START = "<!-- mnemos-session:start -->"
END = "<!-- mnemos-session:end -->"


def visible(record):
    from build_export import SECRET

    for turn in turns(record):
        if turn["branch"] in ("sidechain", "alternate"):
            continue
        if (
            SECRET.search(turn["text"])
            or SECRET.search(str(turn.get("attachments", [])))
            or SECRET.search(str(turn.get("actions", [])))
        ):
            raise ValueError(
                "The visible transcript contains credential-like material. Use reviewed claims only, or supply an explicitly redacted source."
            )
        yield turn


def checkpoint_id(source_key, target=None):
    if target is None:
        return "owner/" + digest(["mnemos-session", source_key])[:32]
    if not isinstance(target, str) or not re.fullmatch(r"owner/[0-9a-f]{32}", target):
        raise ValueError("Use the canonical ID of an existing checkpoint.")
    return target


def checkpoint(db, packet, editor, approval=None, expected_path=None, *, planned_targets=()):
    required = {
        "version",
        "space",
        "category",
        "topic",
        "status",
        "coverage",
        "title",
        "claims",
        "links",
        "base_revision",
    }
    if not isinstance(packet.get("claims"), list) or not 1 <= len(packet["claims"]) <= 32:
        raise ValueError("Use 1 to 32 newly reviewed claims.")
    if not required <= set(packet) <= required | {
        "files",
        "branch_change",
        "checkpoint_target",
    } or packet["status"] not in ("ongoing", "resolved", "reopened"):
        raise ValueError(
            "Supply the selected version, destination, topic, status, coverage, current base revision, title, claims and links"
        )
    if packet["coverage"] not in ("visible conversation", "partial context"):
        raise ValueError("Declare the coverage of the selected source")
    record = source(db, packet["version"])
    if (
        record["kind"] not in ("native", "conversation", "session", "portable")
        or packet["space"] != record["domain"]
    ):
        raise ValueError("Use an imported conversation from the destination space")
    if (
        record["kind"] == "portable"
        and json.loads(record["payload"])["coverage"] == "partial context"
        and packet["coverage"] != "partial context"
    ):
        raise ValueError("The supplied source only covers partial context")
    if (
        packet["category"] not in CATEGORIES
        or not isinstance(packet["topic"], list)
        or not 1 <= len(packet["topic"]) <= 8
    ):
        raise ValueError("Choose a Wiki category and a topic path of 1–8 labels")
    topic = [line(label, 100) for label in packet["topic"]]
    if any(" / " in label for label in topic):
        raise ValueError("Use separate labels for each level of the topic")
    key = record["source_key"]
    note = checkpoint_id(key, packet.get("checkpoint_target"))
    ident = note[6:]
    receipt = digest(packet)
    if approval is not None and approval != receipt:
        raise ValueError("Approve the digest of this exact checkpoint")
    if approval is not None:
        db.execute("BEGIN IMMEDIATE")
        already = db.execute(
            "SELECT note,revision FROM publications WHERE packet=?", (receipt,)
        ).fetchone()
        if already:
            return {
                "id": already["note"],
                "published_revision": already["revision"],
                "already_published": True,
            }
    with editor.rebuild_lock(), editor.owner_mutation_lock():
        checked_path(editor, packet["space"], expected_path)
        editor.require_mutable("owner:" + ident)
        if (
            not (editor.vault / "owner" / (ident + ".md")).exists()
            and db.execute("SELECT 1 FROM publications WHERE note=? LIMIT 1", (note,)).fetchone()
        ):
            raise ValueError("Checkpoint was removed. Restore the note before updating.")
        prior = (
            editor.notes.get(ident) if (editor.vault / "owner" / (ident + ".md")).exists() else None
        )
        marker = "<!-- mnemos-checkpoint " + receipt + " -->"
        if approval is not None and prior and marker in prior["markdown"]:
            if not (record["id"] and "<!-- mnemos-snapshot " in prior["markdown"]):
                raise ValueError("Approved checkpoint metadata is missing")
            db.execute(
                "INSERT INTO publications(packet,note,revision,reviewed_json) VALUES(?,?,?,?)",
                (receipt, note, prior["revision"], json.dumps(packet, ensure_ascii=False)),
            )
            if "owner:" + ident not in editor.workspaces.read()["assignments"]:
                editor.workspaces.assign("owner:" + ident, packet["space"])
            return {"id": note, "published_revision": prior["revision"], "recovered": True}
        if (prior["revision"] if prior else None) != packet["base_revision"]:
            raise ValueError("Checkpoint changed. Review the current revision first.")
        if (
            prior
            and editor.workspaces.read()["assignments"].get("owner:" + ident, "personal")
            != packet["space"]
        ):
            raise ValueError("Destination space has changed")
        if packet.get("checkpoint_target") and not prior:
            raise ValueError("The target checkpoint is missing.")
        history = list(
            db.execute(
                "SELECT reviewed_json,revision FROM publications WHERE note=? AND json_type(reviewed_json,'$.version')='text' ORDER BY rowid DESC",
                (note,),
            )
        )
        last = history[0] if history else None
        previous_packets = [json.loads(row["reviewed_json"]) for row in history]
        previous_source = next(
            (
                previous
                for previous in previous_packets
                if source(db, previous["version"])["source_key"] == key
            ),
            None,
        )
        if last:
            old = json.loads(last[0])
            if prior and {k: v for k, v in old.items() if k != "base_revision"} == {
                k: v for k, v in packet.items() if k != "base_revision"
            }:
                prior_revision = db.execute(
                    "SELECT revision FROM publications WHERE packet=?", (digest(old),)
                ).fetchone()[0]
                if prior_revision == prior["revision"]:
                    if approval is not None:
                        return {
                            "id": note,
                            "published_revision": prior_revision,
                            "already_published": True,
                        }
                    return {
                        "id": note,
                        "current_revision": prior_revision,
                        "review": prior["markdown"],
                        "packet": receipt,
                        "already_published": True,
                    }
            if old.get("status") == "resolved" and packet["status"] == "ongoing":
                raise ValueError("Explicitly reopen a resolved session")
            if previous_source and previous_source["version"] != record["id"]:
                oldrow = source(db, previous_source["version"])
                if (record["source_updated"] or oldrow["source_updated"]) and record[
                    "source_updated"
                ] < oldrow["source_updated"]:
                    raise ValueError("Earlier source version cannot replace a later checkpoint")
                if (
                    db.execute("SELECT rowid FROM versions WHERE id=?", (record["id"],)).fetchone()[
                        0
                    ]
                    < db.execute(
                        "SELECT rowid FROM versions WHERE id=?", (oldrow["id"],)
                    ).fetchone()[0]
                ):
                    raise ValueError("Earlier imported version cannot replace a later checkpoint")
        elif packet.get("checkpoint_target") or packet["status"] == "reopened":
            raise ValueError("Select an existing checkpoint or create one as ongoing or resolved.")
        allow = set()
        actions = attachments = 0
        for turn in visible(record):
            allow.add(turn["id"])
            actions += len(turn.get("actions", []))
            attachments += len(turn.get("attachments", []))
        if previous_source and previous_source["version"] != record["id"]:
            before = {
                t["id"]: t["text"]
                for t in turns(source(db, previous_source["version"]))
                if t["branch"] not in ("sidechain", "alternate")
            }
            after = {
                t["id"]: t["text"]
                for t in turns(record)
                if t["branch"] not in ("sidechain", "alternate")
            }
            if any(after.get(i) != text for i, text in before.items()) and not packet.get(
                "branch_change"
            ):
                raise ValueError(
                    "Source lost or changed prior visible turns. Review the branch change and record its reason."
                )
        if "branch_change" in packet:
            line(packet["branch_change"], 400)
        if not allow or any(
            c["version"] != record["id"] or c["turn"] not in allow for c in packet["claims"]
        ):
            raise ValueError("Cite the selected visible branch")
        review = {k: packet[k] for k in ("title", "space", "category", "claims", "links")}
        if packet.get("checkpoint_target") or (last and old.get("checkpoint_target")):
            # Keep the latest reviewed contribution from each other conversation.
            seen = {key}
            for prior_packet in previous_packets:
                old_key = source(db, prior_packet["version"])["source_key"]
                if old_key in seen:
                    continue
                seen.add(old_key)
                for link in prior_packet["links"]:
                    if link not in review["links"]:
                        review["links"] = [*review["links"], link]
                review["claims"] = [*prior_packet["claims"], *review["claims"]]
        markdown = build(
            db, review, editor, checkpoint_history=True, planned_targets=planned_targets
        )
        heading, _, body = markdown.partition("\n\n")
        metadata = {
            "conversation_id": key,
            "version": record["id"],
            "provider": record["provider"],
            "status": packet["status"],
            "coverage": packet["coverage"],
            "topic": topic,
            "turn_count": len(allow),
            "action_count": actions,
            "attachment_references": attachments,
            "content_policy": "reviewed-claims",
        }
        meta = json.dumps(metadata, ensure_ascii=False, separators=(",", ":"))
        section = (
            f"{START}\n{heading}\n\nWiki category: {packet['category']}\n\n"
            f"**Status** — {packet['status']}\n\n**Topic** — {' / '.join(topic)}\n\n"
            f"**Source coverage** — {packet['coverage']} ({len(allow)} visible turns)\n\n"
            f"{marker}\n<!-- mnemos-snapshot {meta} -->\n\n"
            + body.split("\n\n", 1)[1].rstrip()
            + "\n"
            + END
        )
        file_sets = {}
        for prior_packet in previous_packets:
            if "files" not in prior_packet:
                continue
            prior_record = source(db, prior_packet["version"])
            prior_key = prior_record["source_key"]
            if prior_key not in file_sets:
                file_sets[prior_key] = (prior_record, prior_packet["files"])
        if "files" in packet:
            file_sets[key] = (record, packet["files"])
        elif key in file_sets:
            _, inherited = file_sets[key]
            file_sets[key] = (record, [file for file in inherited if file["turn"] in allow])
        extra = []
        if packet.get("branch_change"):
            extra += ["Branch change: " + packet["branch_change"]]
        rendered_files = []
        for file_key, (file_source, files) in file_sets.items():
            if not isinstance(files, list) or len(files) > 48:
                raise ValueError("Use up to 48 selected evidence files from each conversation")
            valid_turns = (
                allow if file_key == key else {turn["id"] for turn in visible(file_source)}
            )
            from attachments import open_stream

            for file in files:
                if (
                    not isinstance(file, dict)
                    or set(file) != {"turn", "file_id"}
                    or file["turn"] not in valid_turns
                    or not re.fullmatch("[0-9a-f]{32}", str(file["file_id"]))
                ):
                    raise ValueError("Expected a Wiki file ID and its source turn")
                meta, stream = open_stream(editor.attachments, file["file_id"])
                stream.close()
                name = line(meta["name"], 250).replace("[", "(").replace("]", ")")
                provider = line(file_source["provider"], 64)
                rendered_files.append(
                    f"- [{name}](/wiki-editor/api/files/{file['file_id']}) · "
                    f"{provider} turn `{line(file['turn'], 256)}` · source `{file_source['id']}`"
                )
        if rendered_files:
            extra += ["## Selected files", "", *rendered_files]
        if extra:
            section = section.removesuffix(END) + "\n" + "\n".join(extra) + "\n" + END
        text = section + "\n"
        if prior:
            original = prior["markdown"]
            if (
                original.count(START) != 1
                or original.count(END) != 1
                or original.index(START) >= original.index(END)
            ):
                raise ValueError(
                    "Managed checkpoint markers changed. Restore the previous revision or resolve the edit first."
                )
            # Never silently overwrite a human edit inside the generated section.
            if last and old.get("status"):
                prior_receipt = db.execute(
                    "SELECT revision FROM publications WHERE note=? AND json_type(reviewed_json,'$.version')='text' ORDER BY rowid DESC LIMIT 1",
                    (note,),
                ).fetchone()[0]
                if prior["revision"] != prior_receipt:
                    historical = editor.notes.revision(ident, prior_receipt)
                    if (
                        original.partition(START)[2].partition(END)[0]
                        != historical.partition(START)[2].partition(END)[0]
                    ):
                        raise ValueError(
                            "The checkpoint text has manual changes. Move them outside the marked checkpoint before updating."
                        )
            text = original.partition(START)[0] + section + original.partition(END)[2]
        if approval is None:
            return {
                "id": note,
                "current_revision": prior["revision"] if prior else None,
                "review": text,
                "sharing": metadata,
                "packet": receipt,
            }
        register_citations(editor, note, text)
        saved = (
            editor.notes.save(ident, text, prior["revision"])
            if prior
            else editor.workspaces.create_note(editor.notes, text, packet["space"], create_id=ident)
        )
        db.execute(
            "INSERT INTO publications(packet,note,revision,reviewed_json) VALUES(?,?,?,?)",
            (receipt, note, saved["revision"], json.dumps(packet, ensure_ascii=False)),
        )
        return {
            "id": note,
            "published_revision": saved["revision"],
            "status": packet["status"],
            "version": record["id"],
        }
