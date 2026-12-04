"""Load one OpenAI export folder into the `openai` schema, idempotently: the files' fingerprints are kept in `sources`; an unchanged
export is skipped, a changed one replaces every row of the account in one transaction (the caller commits)."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Conversation, Message, Source, Task, Turn

BATCH = 2000


def sync(
    session: Session, account: str, folder: str, label: str | None = None, force: bool = False
) -> dict[str, int] | None:
    """None when unchanged since the last load, {} when the folder holds no export; else counts per kind."""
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
    for t in (Message, Conversation, Turn, Task, Source):
        session.execute(delete(t).where(t.account == account))
    counts = {"conversations": 0, "user": 0, "assistant": 0, "other": 0, "tasks": 0, "turns": 0}
    rows: list[dict] = []
    for conv, msgs in parse.conversations(root):
        c = Conversation(account=account, **conv)
        session.add(c)
        session.flush()
        counts["conversations"] += 1
        for m in msgs:
            rows.append(dict(account=account, conversation_id=c.id, **m))
            counts[m["role"] if m["role"] in ("user", "assistant") else "other"] += 1
            if len(rows) >= BATCH:
                session.execute(insert(Message), rows)
                rows.clear()
    if rows:
        session.execute(insert(Message), rows)
    for task, turns in parse.tasks(root):
        t = Task(account=account, **task)
        session.add(t)
        session.flush()
        counts["tasks"] += 1
        batch = [dict(account=account, task_id=t.id, **tr) for tr in turns]
        counts["turns"] += len(batch)
        if batch:
            session.execute(insert(Turn), batch)
    now = datetime.now(UTC)
    for name, (size, mtime) in prints.items():
        session.add(Source(account=account, source=name, size=size, mtime_ns=mtime, rows=0, loaded_at=now))
    return counts
