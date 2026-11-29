"""Load one Reddit export folder into the `reddit` schema, idempotently: the files' sizes and mtimes are kept in `sources`; an unchanged export is
skipped, a changed one replaces every row of the account in one transaction (the caller commits)."""

from datetime import UTC, datetime

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Collection, Message, Source, Vote

BATCH = 2000


def _insert(session: Session, table: type, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH):
        session.execute(insert(table), rows[i : i + BATCH])


def sync(
    session: Session,
    account: str,
    folder: str,
    label: str | None = None,
    force: bool = False,
    username: str | None = None,
) -> dict[str, int] | None:
    """None when unchanged since the last load, {} when the folder holds no export; else the row counts per table and kind."""
    root = parse.find(folder)
    if root is None:
        return {}
    prints = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in parse.files(root)}
    me = parse.user(username) or parse.username(root)
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label, username=me))
        session.flush()
    else:
        renamed = bool(me and acct.username != me)  # by_owner depends on the name: a changed name reloads
        force = force or renamed
        acct.label = label or acct.label
        acct.username = me or acct.username
    have = {s.source: (s.size, s.mtime_ns) for s in session.query(Source).filter_by(account=account)}
    if not force and have == prints:
        return None
    for t in (Message, Vote, Collection, Source):
        session.execute(delete(t).where(t.account == account))
    counts: dict[str, int] = {}
    msgs: dict[tuple[str, str], dict] = {}  # an id repeated in the export counts once
    for m in parse.messages(root, me):
        msgs.setdefault((m["kind"], m["ext_id"]), dict(account=account, **m))
    rows = list(msgs.values())
    _insert(session, Message, rows)
    for r in rows:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    vs = [dict(account=account, **v) for v in parse.votes(root)]
    _insert(session, Vote, vs)
    cs = [dict(account=account, **c) for c in parse.collections(root)]
    _insert(session, Collection, cs)
    for kind, group in (("vote", vs), ("collection", cs)):
        for r in group:
            k = f"{kind}:{r['kind']}"
            counts[k] = counts.get(k, 0) + 1
    now = datetime.now(UTC)
    for name, (size, mtime) in prints.items():
        session.add(Source(account=account, source=name, size=size, mtime_ns=mtime, rows=0, loaded_at=now))
    return counts
