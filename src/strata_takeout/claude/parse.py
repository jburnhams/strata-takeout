"""Readers for a claude.ai data export folder (the unzipped archive). Each yields plain dicts; nothing here touches the database.

The owner is the one account in `users.json`; a turn is the owner's when its author uuid is theirs (chats: `sender` human in a chat of
their account). Text is taken as exported: a chat turn's `text`, else its text content blocks joined; a design turn's content string
or text blocks; a channel line's `text`, or its `notice.text` for automatic lines."""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

FILES = ("users.json", "conversations.json", "design_chats", "claude_code_cloud/channels")


def when(s: Any) -> datetime | None:
    if not isinstance(s, str) or not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def blocks_text(content: Any) -> str | None:
    """A string, or the `text` of every text block of a content list, joined by blank lines."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            b.get("text") for b in content if isinstance(b, dict) and b.get("type", "text") == "text" and b.get("text")
        ]
        return "\n\n".join(parts) if parts else None
    return None


def _load(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _rows(data: Any) -> list[dict]:
    """The export wraps some lists as {"claude_code_cloud": [...]}: unwrap a one-key dict of a list."""
    if isinstance(data, dict) and len(data) == 1 and isinstance(next(iter(data.values())), list):
        return next(iter(data.values()))
    return data if isinstance(data, list) else []


def owner(root: Path) -> str | None:
    p = root / "users.json"
    users = _rows(_load(p)) if p.exists() else []
    return users[0].get("uuid") if len(users) == 1 else None


def files(root: Path) -> list[Path]:
    """The export files this reader uses (for the fingerprint), relative paths sorted."""
    out = []
    for name in FILES:
        p = root / name
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            out += sorted(q for q in p.rglob("*.json") if q.is_file())
    return out


Conv = dict[str, Any]


def chats(root: Path, me: str | None) -> Iterator[tuple[Conv, list[dict]]]:
    p = root / "conversations.json"
    if not p.exists():
        return
    for c in _rows(_load(p)):
        mine = me is not None and (c.get("account") or {}).get("uuid") == me
        info = {k: v for k, v in c.items() if k != "chat_messages"}
        conv = dict(kind="chat", ext_id=c["uuid"], name=c.get("name") or None, created_at=when(c.get("created_at")),
                    updated_at=when(c.get("updated_at")), info=json.dumps(info, ensure_ascii=False))  # fmt: skip
        msgs = []
        for m in c.get("chat_messages") or []:
            role = "human" if m.get("sender") == "human" else "assistant"
            msgs.append(dict(ext_id=m["uuid"], role=role, by_owner=mine and role == "human", at=when(m.get("created_at")),
                             text=m.get("text") or blocks_text(m.get("content")), parent_ext_id=m.get("parent_message_uuid"),
                             n_files=len(m.get("files") or []) + len(m.get("attachments") or []), raw=json.dumps(m, ensure_ascii=False)))  # fmt: skip
        yield conv, msgs


def designs(root: Path, me: str | None) -> Iterator[tuple[Conv, list[dict]]]:
    d = root / "design_chats"
    if not d.is_dir():
        return
    for p in sorted(d.glob("*.json")):
        c = _load(p)
        info = {k: v for k, v in c.items() if k != "messages"}
        conv = dict(kind="design", ext_id=c["uuid"], name=c.get("title") or None, created_at=when(c.get("created_at")),
                    updated_at=when(c.get("updated_at")), info=json.dumps(info, ensure_ascii=False))  # fmt: skip
        msgs = []
        for m in c.get("messages") or []:
            body = m.get("content") if isinstance(m.get("content"), dict) else {}
            role = "human" if m.get("role") == "user" else "assistant"
            author = body.get("authorAccountUuid")
            msgs.append(dict(ext_id=m["uuid"], role=role, by_owner=role == "human" and me is not None and author in (me, None),
                             at=when(m.get("created_at")) or when(body.get("timestamp")), text=blocks_text(body.get("content")),
                             parent_ext_id=None, n_files=0, raw=json.dumps(m, ensure_ascii=False)))  # fmt: skip
        yield conv, msgs


def channels(root: Path, me: str | None) -> Iterator[tuple[Conv, list[dict]]]:
    d = root / "claude_code_cloud" / "channels"
    if not (d / "channels.json").exists():
        return
    by_channel: dict[str, list[dict]] = {}
    if (d / "messages.json").exists():
        for m in _rows(_load(d / "messages.json")):
            by_channel.setdefault(m.get("channel_id"), []).append(m)
    for c in _rows(_load(d / "channels.json")):
        content = c.get("content") or {}
        conv = dict(kind="channel", ext_id=c["channel_id"], name=content.get("name") or None, created_at=when(c.get("created_at")),
                    updated_at=when(c.get("updated_at")), info=json.dumps(c, ensure_ascii=False))  # fmt: skip
        msgs = []
        for m in by_channel.pop(c["channel_id"], []):
            author = m.get("author_account_uuid")
            role = "human" if author else ("notice" if m.get("notice") else "agent")
            text = m.get("text") or ((m.get("notice") or {}).get("text") if role == "notice" else None)
            msgs.append(dict(ext_id=m["message_id"], role=role, by_owner=me is not None and author == me, at=when(m.get("created_at")),
                             text=text, parent_ext_id=m.get("in_reply_to_message_id") or m.get("thread_root_message_id"),
                             n_files=len(m.get("attachments") or []), raw=json.dumps(m, ensure_ascii=False)))  # fmt: skip
        yield conv, msgs


READERS = (chats, designs, channels)
