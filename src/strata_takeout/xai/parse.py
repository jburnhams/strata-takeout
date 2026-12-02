"""Readers for an xAI (Grok) data export folder (the unzipped archive). Each yields plain dicts; nothing here touches the database.

Only `prod-grok-backend.json` (conversations with their responses, and Grok Imagine posts) and the files of `prod-mc-asset-server/`
(uploaded and generated assets, listed by size only) are read. The account-management file (e-mail, birth date, sessions with IP
addresses and locations, API keys) and the billing file are never opened. A response from `human` is the owner's; everything else
(`assistant`, `ASSISTANT`, `model`) is the assistant's."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BACKEND = "prod-grok-backend.json"
ASSETS = "prod-mc-asset-server"


def backend(root: Path) -> Path | None:
    """The conversations file anywhere under the export folder (the archive nests it under a few directories). When successive exports
    were unpacked into the same folder, the newest one (by modification time, then path) is the export."""
    return max(root.rglob(BACKEND), key=lambda p: (p.stat().st_mtime_ns, str(p)), default=None)


def files(root: Path) -> list[Path]:
    """The export files this reader uses (for the fingerprint): the backend file and every asset file."""
    b = backend(root)
    if b is None:
        return []
    return [b] + sorted(p for p in (b.parent / ASSETS).rglob("*") if p.is_file())


def when(v: Any) -> datetime | None:
    """ISO text, or the export's `{"$date": {"$numberLong": ms}}` (also a bare `$date` ms, ISO or number)."""
    if isinstance(v, dict) and "$date" in v:
        return when(v["$date"])
    if isinstance(v, dict) and "$numberLong" in v:
        return when(v["$numberLong"])
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int | float) or (isinstance(v, str) and v.lstrip("-").isdigit()):
        if int(v) <= 0:  # the export writes 0 for an unknown time
            return None
        try:
            return datetime.fromtimestamp(int(v) / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            return None
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _dump(x: Any) -> str:
    return json.dumps(x, ensure_ascii=False)


def conversations(root: Path) -> Iterator[tuple[dict, list[dict]]]:
    """(conversation, responses): every response once (a repeated response id counts once), parent links as exported."""
    b = backend(root)
    if b is None:
        return
    with open(b, encoding="utf-8") as f:
        data = json.load(f)
    for item in data.get("conversations") or []:
        c = item.get("conversation") or {}
        if not c.get("id"):
            continue
        conv = dict(ext_id=c["id"], name=c.get("title") or None, summary=c.get("summary") or None, created_at=when(c.get("create_time")),
                    updated_at=when(c.get("modify_time")), starred=bool(c.get("starred")), source=c.get("creation_source"),
                    info=_dump(c))  # fmt: skip
        msgs, seen = [], set()
        for it in item.get("responses") or []:
            r = it.get("response") or {}
            rid = r.get("_id")
            if not rid or rid in seen:
                continue
            seen.add(rid)
            human = r.get("sender") == "human"
            msgs.append(dict(ext_id=rid, role="human" if human else "assistant", by_owner=human, at=when(r.get("create_time")),
                             text=r.get("message") or None, parent_ext_id=r.get("parent_response_id") or None,
                             model=r.get("model") or None,
                             n_files=len(r.get("file_attachments") or []) + len(r.get("generated_image_urls") or []), raw=_dump(r)))  # fmt: skip
        yield conv, msgs


def media_posts(root: Path) -> Iterator[dict]:
    b = backend(root)
    if b is None:
        return
    with open(b, encoding="utf-8") as f:
        data = json.load(f)
    for m in data.get("media_posts") or []:
        if m.get("id"):
            yield dict(ext_id=m["id"], media_type=m.get("media_type"), prompt=m.get("original_prompt") or None,
                       at=when(m.get("create_time")), link=m.get("link") or None)  # fmt: skip


def assets(root: Path) -> Iterator[dict]:
    """One row per asset folder (`<id>/content`): the id and byte size; the bytes stay in the extracted tree."""
    b = backend(root)
    if b is None:
        return
    for p in sorted((b.parent / ASSETS).glob("*/content")):
        if p.is_file():
            yield dict(ext_id=p.parent.name, size=p.stat().st_size)
