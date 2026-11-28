"""Load contacts and calendars into the `pim` schema, idempotently: an input's fingerprint (size, mtime) is kept in `sources`; an unchanged one is skipped, a changed or new one
replaces every row of its (account, source) in one transaction, so a re-run never duplicates.

Inputs (`source`): a vCard file or a folder of them (`vcard`; Google Takeout's `Contacts/` holds one folder per group, repeating the same people: a card seen again, by UID else by
name and values, adds its folder name to the person's categories instead of a second row), a calendar file or a folder of them (`ical`, one calendar per file), an Outlook data file
(`pst`: libpst's `readpst` writes its contact folders as .vcf and its calendar folders as .ics, read by the same parsers). A Takeout tree holding both works too."""

import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from strata_takeout.transactions import release

from . import ics, vcf
from .models import Account, Attendee, Calendar, Contact, ContactValue, Event, Source

VCARD, ICAL, PST = "vcard", "ical", "pst"


def files(root: str, ext: str) -> list[str]:
    if os.path.isfile(root):
        return [root] if root.lower().endswith(ext) else []
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs if f.lower().endswith(ext))


def fingerprint(path: str, exts: tuple[str, ...]) -> tuple[str, int, int]:
    size, mtime = 0, 0
    for ext in exts:
        for f in files(path, ext):
            st = os.stat(f)
            size += st.st_size
            mtime = max(mtime, st.st_mtime_ns)
    return path, size, mtime


def _ensure_account(session: Session, account: str, label: str | None) -> None:
    a = session.get(Account, account)
    if a is None:
        session.add(Account(id=account, label=label))
        session.flush()
    elif label:
        a.label = label


def _clear(session: Session, account: str, source: str) -> None:
    session.execute(delete(Contact).where(Contact.account == account, Contact.source == source))  # values cascade
    session.execute(delete(Calendar).where(Calendar.account == account, Calendar.source == source))  # events cascade
    session.execute(delete(Event).where(Event.account == account, Event.source == source))


def _key(c: dict) -> tuple:
    return (
        ("uid", c["ext_id"])
        if c.get("ext_id")
        else ("v", c.get("display_name"), tuple(sorted((v["kind"], v["value"]) for v in c["values"])))
    )


def load_contacts(session: Session, account: str, source: str, root: str, paths: list[str]) -> int:
    """Insert the cards of `paths`; the folder of a file below `root` is a category when the tree has several folders (except the folder of the biggest file, the "all contacts" one). Returns the people loaded."""
    cards = {p: list(vcf.contacts(p)) for p in paths}
    folders = {os.path.dirname(p) for p in paths}
    biggest = max(
        paths, key=lambda p: len(cards[p]), default=None
    )  # the "all contacts" file of a Takeout tree: its folder is not a group
    seen: dict[tuple, dict] = {}
    order: list[dict] = []
    for p in paths:
        cat = (
            os.path.basename(os.path.dirname(p))
            if len(folders) > 1 and os.path.dirname(p) != root and p != biggest
            else None
        )
        for c in cards[p]:
            cats = [x for x in (c["categories"] or "").split(",") if x]
            if cat and cat not in cats:
                cats.append(cat)
            c["categories"] = cats
            k = _key(c)
            if k in seen:
                prev = seen[k]
                prev["categories"] += [x for x in cats if x not in prev["categories"]]
            else:
                seen[k] = c
                order.append(c)
    for c in order:
        row = Contact(
            account=account,
            source=source,
            ext_id=c.get("ext_id"),
            display_name=c.get("display_name"),
            first=c.get("first"),
            middle=c.get("middle"),
            last=c.get("last"),
            prefix=c.get("prefix"),
            suffix=c.get("suffix"),
            nickname=c.get("nickname"),
            organization=c.get("organization"),
            job_title=c.get("job_title"),
            birthday=c.get("birthday"),
            note=c.get("note"),
            categories=",".join(c["categories"]) or None,
            modified_at=c.get("modified_at"),
            raw=c["raw"],
        )
        session.add(row)
        session.flush()
        session.add_all(ContactValue(contact_id=row.id, **v) for v in c["values"])
    return len(order)


def load_calendars(
    session: Session, account: str, source: str, root: str, paths: list[str], name_from_folder: bool = False
) -> int:
    n = 0
    for p in paths:
        rel = os.path.relpath(p, root) if os.path.isdir(root) else os.path.basename(p)
        evs = list(ics.calendar(p))
        if not evs:
            continue
        name = evs[0]["calendar_name"] or (
            os.path.basename(os.path.dirname(p)) if name_from_folder else os.path.splitext(os.path.basename(p))[0]
        )
        cal = session.scalar(
            select(Calendar).where(
                Calendar.account == account,
                Calendar.source == source,
                Calendar.ext_id == (os.path.dirname(rel) if name_from_folder else rel),
            )
        )
        if cal is None:
            cal = Calendar(
                account=account,
                source=source,
                ext_id=os.path.dirname(rel) if name_from_folder else rel,
                name=name,
                timezone=evs[0]["calendar_tz"],
            )
            session.add(cal)
            session.flush()
        for e in evs:
            ev = Event(
                account=account,
                source=source,
                calendar_id=cal.id,
                **{
                    k: e.get(k)
                    for k in (
                        "uid",
                        "recurrence_id",
                        "summary",
                        "description",
                        "location",
                        "start_at",
                        "end_at",
                        "tz",
                        "status",
                        "transparency",
                        "rrule",
                        "exdates",
                        "organizer",
                        "categories",
                        "sequence",
                        "created_at",
                        "modified_at",
                        "raw",
                    )
                },
                all_day=bool(e.get("all_day")),
            )
            session.add(ev)
            session.flush()
            session.add_all(Attendee(event_id=ev.id, **a) for a in e["attendees"])
            n += 1
    return n


def _record(session: Session, account: str, source: str, fp: tuple[str, int, int], n: int) -> None:
    row = session.get(Source, (account, source))
    path, size, mtime = fp
    now = datetime.now(UTC)
    if row is None:
        session.add(Source(account=account, source=source, path=path, size=size, mtime_ns=mtime, rows=n, loaded_at=now))
    else:
        row.path, row.size, row.mtime_ns, row.rows, row.loaded_at = path, size, mtime, n, now


def _unchanged(session: Session, account: str, source: str, fp: tuple[str, int, int], force: bool) -> bool:
    row = session.get(Source, (account, source))
    return bool(not force and row and (row.path, row.size, row.mtime_ns) == fp)


def sync(
    session: Session,
    account: str,
    path: str,
    label: str | None = None,
    force: bool = False,
    workdir: str | None = None,
    readpst: str = "readpst",
) -> dict[str, int | None]:
    """{source: rows loaded (contacts + events), or None when unchanged} for what `path` holds. The caller commits."""
    out: dict[str, int | None] = {}
    if os.path.isfile(path) and path.lower().endswith(".pst"):
        _ensure_account(session, account, label)
        fp = fingerprint(path, (".pst",))
        if _unchanged(session, account, PST, fp, force):
            return {PST: None}
        release(session)  # readpst's export takes minutes: not inside a transaction (transactions.py)
        if shutil.which(readpst) is None:
            raise SystemExit(f"{readpst} not found: install libpst (setting `pim_readpst`)")
        tmp = tempfile.mkdtemp(prefix="strata-pim-", dir=workdir or None)
        try:
            r = subprocess.run(
                [readpst, "-q", "-r", "-e", "-cv", "-8", "-D", "-o", tmp, path], capture_output=True, text=True
            )
            if r.returncode != 0:
                raise RuntimeError(f"readpst failed ({r.returncode}): {r.stderr.strip()[:300]}")
            _clear(session, account, PST)
            n = load_contacts(session, account, PST, tmp, files(tmp, ".vcf")) + load_calendars(
                session, account, PST, tmp, files(tmp, ".ics"), name_from_folder=True
            )
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        _record(session, account, PST, fp, n)
        return {PST: n}
    for source, ext in ((VCARD, ".vcf"), (ICAL, ".ics")):
        found = files(path, ext)
        if not found:
            continue
        _ensure_account(session, account, label)
        fp = fingerprint(path, (ext,))
        if _unchanged(session, account, source, fp, force):
            out[source] = None
            continue
        _clear(session, account, source)
        n = (
            load_contacts(session, account, source, path, found)
            if source == VCARD
            else load_calendars(session, account, source, path, found)
        )
        _record(session, account, source, fp, n)
        out[source] = n
    return out
