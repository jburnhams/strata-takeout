"""Load the `posts` sources of one account, idempotently: each source's files (size, mtime) are kept in `sources`; an
unchanged source is skipped, a changed one replaces that source's rows (the caller commits, in one transaction)."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from . import parse
from .models import Account, Message, Source


def _print(files: list[Path]) -> tuple[int, int]:
    """One fingerprint for a source's files: total size and newest mtime."""
    return sum(p.stat().st_size for p in files), max(p.stat().st_mtime_ns for p in files)


def sync(
    session: Session, account: str, paths: dict[str, str], label: str | None = None, force: bool = False
) -> dict[str, int | None]:
    """`paths` maps a source (`parse.READERS`) to its file or folder. Per source: rows loaded, None when unchanged, 0 when
    the path holds nothing to read. Raises KeyError on an unknown source."""
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    out: dict[str, int | None] = {}
    for source, where in paths.items():
        reader, files_of = parse.READERS[source]
        root = Path(where)
        files = files_of(root)
        if not files:
            out[source] = 0
            continue
        size, mtime = _print(files)
        old = session.get(Source, (account, source))
        if not force and old is not None and (old.path, old.size, old.mtime_ns) == (str(root), size, mtime):
            out[source] = None
            continue
        session.execute(delete(Message).where(Message.account == account, Message.source == source))
        seen: set[str] = set()
        rows = []
        for r in reader(root):
            if not r["ext_id"] or r["ext_id"] in seen:  # an export that repeats a record counts it once
                continue
            seen.add(r["ext_id"])
            rows.append(dict(account=account, source=source, **r))
        if rows:
            session.execute(insert(Message), rows)
        if old is not None:
            session.delete(old)
            session.flush()
        session.add(Source(account=account, source=source, path=str(root), size=size, mtime_ns=mtime, rows=len(rows),
                           loaded_at=datetime.now(UTC)))  # fmt: skip
        out[source] = len(rows)
    return out
