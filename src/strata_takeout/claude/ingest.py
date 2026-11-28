"""Load one claude.ai export folder into the `claude` schema, idempotently: the files' fingerprints are kept in `sources`; an unchanged
export is skipped, a changed one replaces every row of the account in one transaction (the caller commits)."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Conversation, Message, Source

BATCH = 2000


def sync(
    session: Session, account: str, folder: str, label: str | None = None, force: bool = False
) -> dict[str, int] | None:
    """None when unchanged since the last load, {} when the folder holds no export; else counts per kind and role."""
    root = Path(folder)
    found = parse.files(root)
    if not found:
        return {}
    prints = {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns) for p in found}
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    have = {s.source: (s.size, s.mtime_ns) for s in session.query(Source).filter_by(account=account)}
    if not force and have == prints:
        return None
    for t in (Message, Conversation, Source):
        session.execute(delete(t).where(t.account == account))
    me = parse.owner(root)
    counts: dict[str, int] = {}
    rows: list[dict] = []
    for reader in parse.READERS:
        for conv, msgs in reader(root, me):
            c = Conversation(account=account, **conv)
            session.add(c)
            session.flush()
            counts[conv["kind"]] = counts.get(conv["kind"], 0) + 1
            seen: set[str] = set()
            for m in msgs:
                if m["ext_id"] in seen:  # a repeated turn in the export counts once
                    continue
                seen.add(m["ext_id"])
                rows.append(dict(account=account, kind=conv["kind"], conversation_id=c.id, **m))
                key = f"{conv['kind']}:{m['role']}"
                counts[key] = counts.get(key, 0) + 1
                if len(rows) >= BATCH:
                    session.execute(insert(Message), rows)
                    rows.clear()
    if rows:
        session.execute(insert(Message), rows)
    now = datetime.now(UTC)
    for name, (size, mtime) in prints.items():
        session.add(Source(account=account, source=name, size=size, mtime_ns=mtime, rows=0, loaded_at=now))
    return counts
