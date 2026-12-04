"""Readers for an OpenAI (ChatGPT) data export folder (the unzipped archive). Each yields plain dicts; nothing here touches the database.

Read: `conversations-*.json` (the chats: each one a tree of messages in `mapping`, every branch kept) and `codex-*.json` (the Codex
coding tasks: each a list of turns). Not read: the account and settings files (`user.json`, `user_settings.json`, billing, ads), the
rendered `index.html`, the attachments (`file-*.dat`, `file_*.dat`: their names are kept as assets by filecat, not here) and the
summaries and library listings. A message's text is its `text` or `multimodal_text` parts; `thoughts` and `reasoning_recap` (the
model's reasoning) stay in `raw` only."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CHATS = "conversations-*.json"
CODEX = "codex-*.json"
TEXT_TYPES = ("text", "multimodal_text")


def files(root: Path) -> list[Path]:
    """The export files this reader uses (for the fingerprint), anywhere under the folder."""
    return sorted(p for pattern in (CHATS, CODEX) for p in root.rglob(pattern) if p.is_file())


def when(v: Any) -> datetime | None:
    """The export's Unix seconds (a float); None when unset or unreadable."""
    if isinstance(v, bool) or not isinstance(v, int | float) or v <= 0:
        return None
    try:
        return datetime.fromtimestamp(float(v), UTC)
    except (ValueError, OverflowError, OSError):
        return None


def _dump(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False)


def _load(path: Path) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def conversations(root: Path) -> Iterator[tuple[dict, list[dict]]]:
    """(conversation, messages): every message node that carries a message, once per id, with its parent link as exported."""
    seen: set[str] = set()
    for path in sorted(root.rglob(CHATS)):
        for c in _load(path):
            cid = c.get("id")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            info = {k: v for k, v in c.items() if k != "mapping"}  # the tree is in the messages
            conv = dict(ext_id=cid, title=c.get("title") or None, created_at=when(c.get("create_time")),
                        updated_at=when(c.get("update_time")), archived=bool(c.get("is_archived")),
                        starred=bool(c.get("is_starred")), model=c.get("default_model_slug") or None, info=_dump(info))  # fmt: skip
            msgs, mseen = [], set()
            for node_id, node in (c.get("mapping") or {}).items():
                m = node.get("message") if isinstance(node, dict) else None
                if not m:
                    continue
                mid = m.get("id") or node_id
                if mid in mseen:
                    continue
                mseen.add(mid)
                role = (m.get("author") or {}).get("role") or "unknown"
                content = m.get("content") or {}
                ctype = content.get("content_type")
                parts = content.get("parts") or []
                text = "\n".join(p for p in parts if isinstance(p, str)) if ctype in TEXT_TYPES else ""
                msgs.append(dict(ext_id=mid, role=role, by_owner=role == "user", at=when(m.get("create_time")),
                                 text=text or None, content_type=ctype, parent_ext_id=node.get("parent") or None,
                                 model=(m.get("metadata") or {}).get("model_slug") or None,
                                 n_files=sum(1 for p in parts if isinstance(p, dict)), raw=_dump(m)))  # fmt: skip
            yield conv, msgs


def tasks(root: Path) -> Iterator[tuple[dict, list[dict]]]:
    """(task, turns): one Codex task with its turns in order; a turn's text is the text of its input items."""
    seen: set[str] = set()
    for path in sorted(root.rglob(CODEX)):
        for t in _load(path):
            tid = t.get("id")
            if not tid or tid in seen:
                continue
            seen.add(tid)
            task = dict(ext_id=tid, title=t.get("title") or None, archived=bool(t.get("archived")),
                        info=_dump({k: v for k, v in t.items() if k != "turns"}))  # fmt: skip
            turns = []
            for seq, tr in enumerate(t.get("turns") or []):
                texts = [c["text"] for it in tr.get("input_items") or [] if isinstance(it, dict)
                         for c in it.get("content") or [] if isinstance(c, dict) and isinstance(c.get("text"), str)]  # fmt: skip
                turns.append(dict(ext_id=tr.get("id") or f"{tid}#{seq}", seq=seq, role=tr.get("role") or "unknown",
                                  text="\n".join(texts) or None, raw=_dump(tr)))  # fmt: skip
            yield task, turns
