"""Load a folder of phone SMS backups into the `sms` schema, idempotently. The backups repeat each other (every new one holds the older messages
too), so all files are read, newest first, and a message is kept once (`parse.make_key`); the folder's file fingerprints are kept in `sources`:
an unchanged set is skipped, a changed one replaces every row of the account in one transaction. MMS files are written under `media_dir`
(relative path in `parts.path`) when one is given, so a filecat catalogue of that folder picks them up."""

import mimetypes
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Message, Part, Source

BATCH = 5000


def find(root: Path) -> list[tuple[Path, str]]:
    """Backup files under `root` (any depth) with the reader each wants, newest name first."""
    out = []
    for p in sorted(root.rglob("*"), reverse=True):
        if p.is_file() and (fmt := parse.detect(p)):
            out.append((p, fmt))
    return out


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "part"


def _write_media(media_dir: str, account: str, key: str, seq: int, ct: str, name: str | None, data: bytes) -> str:
    ext = os.path.splitext(name or "")[1] or mimetypes.guess_extension(ct) or ".bin"
    rel = os.path.join(_safe(account), key[:2], f"{key}-{seq}{ext if len(ext) <= 8 else '.bin'}")
    dest = Path(media_dir) / rel
    if not dest.exists() or dest.stat().st_size != len(data):
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)
    return rel


def _flush(session: Session, model, rows: list[dict]) -> None:
    if rows:
        session.execute(insert(model), rows)
        rows.clear()


def sync_folder(
    session: Session, account: str, root: str, label: str | None = None, force: bool = False, media_dir: str | None = None,
) -> dict[str, int] | None:  # fmt: skip
    """None when the folder is unchanged since the last load, {} when it holds no backup files. The caller commits."""
    files = find(Path(root))
    if not files:
        return {}
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    prints = {p.name: (fmt, p.stat().st_size, p.stat().st_mtime_ns) for p, fmt in files}
    have = {s.source: (s.format, s.size, s.mtime_ns) for s in session.query(Source).filter_by(account=account)}
    if not force and have == prints:
        return None
    for t in (Part, Message, Source):
        session.execute(delete(t).where(t.account == account))
    seen: set[str] = set()
    msgs: list[dict] = []
    parts: list[dict] = []
    counts = {"sms": 0, "mms": 0, "parts": 0, "files": len(files)}
    per_file: dict[str, int] = {}
    for path, fmt in files:  # newest first: the latest copy of a message wins
        for m in parse.READERS[fmt](path):
            if m["key"] in seen:
                continue
            seen.add(m["key"])
            ps = m.pop("parts")
            for i, p in enumerate(ps):
                rel = (
                    _write_media(media_dir, account, m["key"], i, p["ct"], p["name"], p["data"])
                    if media_dir and p["data"]
                    else None
                )
                parts.append(dict(account=account, message_key=m["key"], seq=i, ct=p["ct"], name=p["name"], text=p["text"], path=rel,
                                  size=len(p["data"]) if p["data"] else None))  # fmt: skip
            msgs.append(dict(account=account, source=path.name, has_attachments=any(p["data"] for p in ps), **m))
            counts[m["kind"]] += 1
            counts["parts"] += len(ps)
            per_file[path.name] = per_file.get(path.name, 0) + 1
            if len(msgs) >= BATCH:
                _flush(session, Message, msgs)
            if len(parts) >= BATCH:
                _flush(session, Part, parts)
    _flush(session, Message, msgs)
    _flush(session, Part, parts)
    now = datetime.now(UTC)
    for name, (fmt, size, mtime) in prints.items():
        session.add(
            Source(
                account=account,
                source=name,
                format=fmt,
                size=size,
                mtime_ns=mtime,
                rows=per_file.get(name, 0),
                loaded_at=now,
            )
        )
    return counts
