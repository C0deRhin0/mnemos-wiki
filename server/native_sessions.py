"""Decode one explicitly selected native terminal conversation file."""

import json
from datetime import datetime


def selected_session(stream, provider):
    if provider not in ("codex", "claude-code", "hermes"):
        raise ValueError("Choose codex, claude-code or hermes for native JSONL")
    records = []
    session_id = None
    seen = {}
    pending_actions = []
    title = None
    events = []
    visible_chars = 0
    fallback_chars = 0
    last_timestamp = 0
    for number, line in enumerate(stream, 1):
        if len(line) > 128 * 1024 * 1024:
            raise ValueError("A single native event exceeds 128 Mi characters")
        if not line.strip():
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("Invalid session record")
        stamp = event.get("timestamp")
        if isinstance(stamp, (int, float)) and 0 < stamp < 1e12:
            last_timestamp = max(last_timestamp, stamp)
        if isinstance(stamp, str):
            try:
                last_timestamp = max(
                    last_timestamp, datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                )
            except (ValueError, OSError, OverflowError):
                pass
        role = None
        if provider == "codex":
            payload = event.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            if event.get("type") == "session_meta":
                candidate = payload.get("id")
            else:
                candidate = None
            if event.get("type") == "response_item" and payload.get("type") == "message":
                role = payload.get("role")
            if (
                not records
                and event.get("type") == "event_msg"
                and payload.get("type") in ("user_message", "agent_message")
            ):
                text = payload.get("message")
                if isinstance(text, str) and text.strip():
                    fallback_chars += len(text)
                    if fallback_chars > 128 * 1024 * 1024:
                        raise ValueError("Visible conversation exceeds 128 Mi characters")
                    events.append(
                        {
                            "id": f"line-{number}",
                            "role": "user" if payload["type"] == "user_message" else "assistant",
                            "branch": "recorded",
                            "text": text,
                        }
                    )
            turn = payload.get("id") or f"line-{number}"
            parts = payload.get("content", [])
        else:
            candidate = event.get("sessionId")
            if provider == "hermes" and event.get("type") == "metadata":
                title = event.get("title")
            payload = event.get("message") or {}
            if not isinstance(payload, dict):
                continue
            if event.get("type") in ("user", "assistant") and not event.get("isMeta"):
                role = payload.get("role")
            turn = event.get("uuid") or f"line-{number}"
            parts = payload.get("content", [])
        if candidate:
            if session_id and candidate != session_id:
                raise ValueError("File contains multiple sessions")
            session_id = candidate
        actions = []
        if (
            provider == "codex"
            and event.get("type") == "response_item"
            and payload.get("type")
            in (
                "function_call",
                "custom_tool_call",
                "function_call_output",
                "custom_tool_call_output",
            )
        ):
            actions.append(
                {
                    "event": payload["type"],
                    "tool": str(payload.get("name") or "")[:100],
                    "call_id": str(payload.get("call_id") or "")[:160],
                }
            )
        if provider == "claude-code" and isinstance(parts, list):
            for item in parts:
                if isinstance(item, dict) and item.get("type") in ("tool_use", "tool_result"):
                    actions.append(
                        {
                            "event": item["type"],
                            "tool": str(item.get("name") or "")[:100],
                            "call_id": str(item.get("id") or item.get("tool_use_id") or "")[:160],
                        }
                    )
        if provider == "hermes" and event.get("type") == "tool_event":
            actions.append(
                {
                    "event": "tool_result",
                    "tool": str(event.get("tool") or "")[:100],
                    "call_id": str(event.get("call_id") or "")[:160],
                }
            )
        if actions:
            if records:
                records[-1].setdefault("actions", []).extend(actions)
            else:
                pending_actions.extend(actions)
        if (
            role not in ("user", "assistant")
            or payload.get("channel") == "analysis"
            or payload.get("recipient") not in (None, "all")
        ):
            continue
        if isinstance(parts, str):
            parts = [{"type": "text", "text": parts}]
        texts = []
        attachments = []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("type") in ("text", "input_text", "output_text") and isinstance(
                part.get("text"), str
            ):
                texts.append(part["text"])
            elif part.get("type") in ("image", "input_image", "document", "file", "input_file"):
                label = part.get("filename") or part.get("title") or part.get("name")
                attachments.append(
                    {"type": part["type"], "name": label[:250] if isinstance(label, str) else None}
                )
        text = "\n".join(texts)
        if not text.strip() and attachments:
            text = "[Attachment]"
        if not text.strip():
            continue
        item = {
            "id": turn,
            "role": role,
            "branch": "sidechain" if event.get("isSidechain") else "recorded",
            "text": text,
        }
        if pending_actions:
            item["actions"] = pending_actions
            pending_actions = []
        if attachments:
            item["attachments"] = attachments
        if event.get("timestamp"):
            item["timestamp"] = event["timestamp"]
        if event.get("parentUuid"):
            item["parent"] = event["parentUuid"]
        if not records:
            events.clear()
        if turn in seen:
            if item != seen[turn]:
                raise ValueError("Conflicting native turn ID")
            continue
        visible_chars += len(text)
        if visible_chars > 128 * 1024 * 1024:
            raise ValueError("Visible conversation text exceeds 128 Mi characters")
        seen[turn] = item
        records.append(item)
    if not records and events:
        records = events
    if not session_id or not records:
        raise ValueError("No native session ID or visible conversation turns")
    return session_id, {"turns": records, "title": title, "update_time": last_timestamp}
