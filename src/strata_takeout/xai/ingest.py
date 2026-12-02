"""Load one xAI (Grok) export folder into the `xai` schema, idempotently: the files' fingerprints are kept in `sources`; an unchanged
export is skipped, a changed one replaces every row of the account in one transaction (the caller commits)."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Asset, Conversation, MediaPost, Message, Source

BATCH = 2000


def sync(
    session: Session, account: str, folder: str, label: str | None = None, force: bool = False
) -> dict[str, int] | None:
    """None when unchanged since the last load, {} when the folder holds no export; else counts per kind."""
    root = Path(folder)
    found = parse.files(root)
    if not found:
        return {}
    base = parse.backend(root).parent  # type: ignore[union-attr]
    prints = {str(p.relative_to(base)): (p.stat().st_size, p.stat().st_mtime_ns) for p in found}
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    have = {s.source: (s.size, s.mtime_ns) for s in session.query(Source).filter_by(account=account)}
    if not force and have == prints:
        return None
    for t in (Message, Conversation, MediaPost, Asset, Source):
        session.execute(delete(t).where(t.account == account))
    counts = {"conversations": 0, "human": 0, "assistant": 0, "media_posts": 0, "assets": 0}
    rows: list[dict] = []
    for conv, msgs in parse.conversations(root):
        c = Conversation(account=account, **conv)
        session.add(c)
        session.flush()
        counts["conversations"] += 1
        for m in msgs:
            rows.append(dict(account=account, conversation_id=c.id, **m))
            counts[m["role"]] += 1
            if len(rows) >= BATCH:
                session.execute(insert(Message), rows)
                rows.clear()
    if rows:
        session.execute(insert(Message), rows)
    for table, reader, key in ((MediaPost, parse.media_posts, "media_posts"), (Asset, parse.assets, "assets")):
        batch = [dict(account=account, **r) for r in reader(root)]
        counts[key] = len(batch)
        if batch:
            session.execute(insert(table), batch)
    now = datetime.now(UTC)
    for name, (size, mtime) in prints.items():
        session.add(Source(account=account, source=name, size=size, mtime_ns=mtime, rows=0, loaded_at=now))
    return counts
