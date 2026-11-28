"""Load the system databases of an encrypted iOS backup (messages, contacts, calendar, call history) into the
`iphone` schema, idempotently: the backup's manifest/status fingerprint is kept in `sources`; an unchanged backup is
skipped, a changed one replaces every row of its account in one transaction."""

import os
import tempfile
from datetime import UTC, datetime

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from strata_takeout.transactions import release
from strata_takeout.whatsapp import ios_backup

from . import parse
from .models import Account, Attachment, Calendar, Call, Chat, Contact, ContactValue, Event, Handle, Message, Source

SOURCE = "ios-backup"
BATCH = 5000
# (domain, relative path) of each database inside the backup
FILES = {
    "sms": ("HomeDomain", "Library/SMS/sms.db"),
    "contacts": ("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb"),
    "calendar": ("HomeDomain", "Library/Calendar/Calendar.sqlitedb"),
    "calls": ("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata"),
}
TABLES = (Message, Attachment, Chat, Handle, ContactValue, Contact, Event, Calendar, Call)


def _insert(session: Session, model, account: str, rows) -> int:
    n, batch = 0, []
    for r in rows:
        batch.append(dict(account=account, **r))
        n += 1
        if len(batch) >= BATCH:
            session.execute(insert(model), batch)
            batch = []
    if batch:
        session.execute(insert(model), batch)
    return n


def load(session: Session, account: str, dbs: dict[str, str]) -> dict[str, int]:
    """`dbs` maps a name from FILES to a decrypted database file; missing ones are skipped. Replaces the account's rows."""
    for t in TABLES:
        session.execute(delete(t).where(t.account == account))
    counts: dict[str, int] = {}
    if "sms" in dbs:
        con = parse.open_ro(dbs["sms"])
        try:
            _insert(session, Handle, account, parse.handles(con))
            counts["chats"] = _insert(session, Chat, account, parse.chats(con))
            counts["messages"] = _insert(session, Message, account, parse.messages(con))
            counts["attachments"] = _insert(session, Attachment, account, parse.attachments(con))
        finally:
            con.close()
    if "contacts" in dbs:
        con = parse.open_ro(dbs["contacts"])
        try:
            people, values = parse.contacts(con)
        finally:
            con.close()
        counts["contacts"] = _insert(session, Contact, account, people)
        _insert(session, ContactValue, account, values)
        counts["contact_values"] = len(values)
    if "calendar" in dbs:
        con = parse.open_ro(dbs["calendar"])
        try:
            _insert(session, Calendar, account, parse.calendars(con))
            counts["events"] = _insert(session, Event, account, parse.events(con))
        finally:
            con.close()
    if "calls" in dbs:
        con = parse.open_ro(dbs["calls"])
        try:
            counts["calls"] = _insert(session, Call, account, parse.calls(con))
        finally:
            con.close()
    return counts


def sync_backup(
    session: Session, account: str, backup_dir: str, password: str, label: str | None = None, force: bool = False,
    workdir: str | None = None,
) -> dict[str, int] | None:  # fmt: skip
    """Decrypt the databases (into `workdir`, or a temporary folder removed afterwards) and load them. None when the
    backup is unchanged since the last load, {} when `backup_dir` is not a backup. The caller commits."""
    if not ios_backup.is_backup(backup_dir):
        return {}
    size, mtime, key = ios_backup.fingerprint(backup_dir)
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    prev = session.get(Source, (account, SOURCE))
    if not force and prev and (prev.size, prev.mtime_ns, prev.path) == (size, mtime, key):
        return None
    release(session)  # decrypting takes minutes: not inside a transaction (transactions.py)
    backup = ios_backup.open_backup(backup_dir, password)
    with tempfile.TemporaryDirectory(dir=workdir) if workdir else tempfile.TemporaryDirectory() as tmp:
        dbs: dict[str, str] = {}
        for name, (domain, rel) in FILES.items():
            out = os.path.join(tmp, name + ".db")
            try:
                backup.extract_file(relative_path=rel, domain_like=domain, output_filename=out)
            except Exception as e:  # the library raises bare exceptions for a file the backup does not hold
                if isinstance(e, FileNotFoundError | KeyError | ValueError) or "not found" in str(e).lower():
                    continue
                raise
            dbs[name] = out
        if not dbs:
            return {}
        counts = load(session, account, dbs)
    session.flush()
    rows = sum(counts.values())
    now = datetime.now(UTC)
    if prev is None:
        session.add(
            Source(account=account, source=SOURCE, path=key, size=size, mtime_ns=mtime, rows=rows, loaded_at=now)
        )
    else:
        prev.path, prev.size, prev.mtime_ns, prev.rows, prev.loaded_at = key, size, mtime, rows, now
    return counts
