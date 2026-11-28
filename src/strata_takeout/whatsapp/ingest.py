"""Load a decrypted Android `msgstore.db` (and `wa.db`) into the `whatsapp` schema, idempotently: the files' fingerprint
(size, mtime, the media folders and how many files they hold) is kept in `sources`; an unchanged one is skipped, a
changed or new one replaces every row of its (account, source) in one transaction, so a re-run never duplicates."""

import glob
import os
from datetime import UTC, datetime

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from strata_takeout.transactions import release

from . import ios, ios_backup, parse, windows
from .models import Account, Chat, Contact, Message, Participant, Source

SOURCE = "android-msgstore"
IOS_SOURCE = "ios-chatstorage"
BATCH = 5000


def find_db(tree: str, name: str = "msgstore.db") -> str | None:
    """`tree` itself when it is the file, else the shallowest `name` under it (a backup is often unpacked into a subfolder)."""
    if os.path.isfile(tree):
        return tree if os.path.basename(tree) == name else None
    hits = sorted(
        glob.glob(os.path.join(glob.escape(tree), "**", name), recursive=True), key=lambda p: (p.count(os.sep), p)
    )
    return hits[0] if hits else None


def load(
    session: Session, account: str, source: str, db: str, wa_db: str | None, found: parse.MediaIndex, reader=parse
) -> dict[str, int]:
    """`reader` is `parse` (Android msgstore) or `ios` (ChatStorage): both yield the same row dicts."""
    for t in (Message, Chat, Contact, Participant):
        session.execute(delete(t).where(t.account == account, t.source == source))
    con = parse.open_ro(db)
    try:
        n, batch = 0, []
        chats: dict[str, dict] = {}
        for m in reader.messages(con, found):
            batch.append(dict(account=account, source=source, **m))
            c = chats.setdefault(m["chat_jid"], dict(first_at=None, last_at=None, message_count=0))
            c["message_count"] += 1
            if m["at"]:
                c["first_at"] = min(filter(None, [c["first_at"], m["at"]]))
                c["last_at"] = max(filter(None, [c["last_at"], m["at"]]))
            n += 1
            if len(batch) >= BATCH:
                session.execute(insert(Message), batch)
                batch = []
        if batch:
            session.execute(insert(Message), batch)
        subj = reader.subjects(con)
        session.execute(
            insert(Chat),
            [
                dict(account=account, source=source, jid=j, subject=subj.get(j), is_group=j.endswith("@g.us"), **c)
                for j, c in chats.items()
            ],
        ) if chats else None
        people = {p["jid"] + "\0" + p["group_jid"]: p for p in reader.participants(con)}
        if people:
            session.execute(insert(Participant), [dict(account=account, source=source, **p) for p in people.values()])
        found_contacts = ios.contacts(con) if reader is ios else (parse.contacts(wa_db) if wa_db else [])
    finally:
        con.close()
    contacts = {c["jid"]: c for c in found_contacts}
    if contacts:
        session.execute(insert(Contact), [dict(account=account, source=source, **c) for c in contacts.values()])
    return dict(messages=n, chats=len(chats), contacts=len(contacts), participants=len(people))


def sync_account(
    session: Session, account: str, tree: str, media_roots: list[str], label: str | None = None, force: bool = False
) -> dict[str, int] | None:
    """Counts of what was loaded, None when unchanged, {} when `tree` holds no msgstore.db. The caller commits."""
    db = find_db(tree)
    if db is None:
        return {}
    wa_db = find_db(os.path.dirname(db), "wa.db")
    roots = [r for r in media_roots if os.path.isdir(r)]
    st, wa_st = os.stat(db), os.stat(wa_db) if wa_db else None
    found = parse.index_media(roots)
    # everything the rows depend on: each database's own size and mtime, and which file name sits at which path (a
    # moved or replaced media file changes `media_file`), so any of them reloads
    mapping = found.signature()
    wa_key = f"{wa_st.st_size}:{wa_st.st_mtime_ns}" if wa_st else ""
    key = "|".join([db, wa_db or "", wa_key, *roots, f"media={len(found)}:{mapping}"])
    size, mtime = st.st_size, st.st_mtime_ns
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    prev = session.get(Source, (account, SOURCE))
    if not force and prev and (prev.size, prev.mtime_ns, prev.path) == (size, mtime, key):
        windows.backfill(
            session, account, SOURCE
        )  # an account loaded before windows existed gets them without a reload
        return None
    counts = load(session, account, SOURCE, db, wa_db, found)
    session.flush()
    windows.rebuild(session, account, SOURCE)  # conversation windows for search by meaning (embedded by `embed`)
    now = datetime.now(UTC)
    if prev is None:
        session.add(
            Source(
                account=account,
                source=SOURCE,
                path=key,
                size=size,
                mtime_ns=mtime,
                rows=counts["messages"],
                loaded_at=now,
            )
        )
    else:
        prev.path, prev.size, prev.mtime_ns, prev.rows, prev.loaded_at = key, size, mtime, counts["messages"], now
    return counts


def _touch_source(session: Session, account: str, source: str, key: str, size: int, mtime: int, rows: int) -> None:
    now = datetime.now(UTC)
    prev = session.get(Source, (account, source))
    if prev is None:
        session.add(
            Source(account=account, source=source, path=key, size=size, mtime_ns=mtime, rows=rows, loaded_at=now)
        )
    else:
        prev.path, prev.size, prev.mtime_ns, prev.rows, prev.loaded_at = key, size, mtime, rows, now


def sync_ios(
    session: Session,
    account: str,
    backup_dir: str,
    password: str,
    media_dir: str | None,
    workdir: str,
    label: str | None = None,
    force: bool = False,
    with_media: bool = True,
) -> dict[str, int] | None:
    """Load WhatsApp from an encrypted iOS backup. The database (and, with `media_dir`, the media) is decrypted into
    `workdir` / `media_dir` first; the backup itself is only read. None when the backup is unchanged since the last
    load, {} when it holds no WhatsApp database. The caller commits."""
    if not ios_backup.is_backup(backup_dir):
        return {}
    size, mtime, key = ios_backup.fingerprint(backup_dir)
    acct = session.get(Account, account)
    if acct is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        acct.label = label
    prev = session.get(Source, (account, IOS_SOURCE))
    if not force and prev and (prev.size, prev.mtime_ns, prev.path) == (size, mtime, key):
        windows.backfill(session, account, IOS_SOURCE)
        return None
    release(session)  # decrypting the database and media takes minutes: not inside a transaction (transactions.py)
    backup = ios_backup.open_backup(backup_dir, password)
    db = ios_backup.extract_db(backup, workdir)
    if db is None:
        return {}
    extracted = ios_backup.extract_media(backup, media_dir) if media_dir and with_media else 0
    found = parse.index_media([media_dir] if media_dir and os.path.isdir(media_dir) else [])
    counts = load(session, account, IOS_SOURCE, db, None, found, reader=ios)
    counts["media_extracted"] = extracted
    session.flush()
    windows.rebuild(session, account, IOS_SOURCE)
    _touch_source(session, account, IOS_SOURCE, key, size, mtime, counts["messages"])
    return counts
