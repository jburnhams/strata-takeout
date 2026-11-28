"""Readers for the iOS system databases in a backup: `sms.db`, `AddressBook.sqlitedb`, `Calendar.sqlitedb`,
`CallHistory.storedata`. Read-only, standard library only, tolerant of versions (a column that is not there reads as
NULL). Each reader yields row dicts ready for the models. Never prints or logs content."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
# ABMultiValue.property -> kind
PROPERTIES = {3: "phone", 4: "email", 5: "address", 12: "date", 13: "url", 22: "profile", 46: "profile"}
REACTION_MIN, REACTION_MAX = 2000, 3999  # associated_message_type: tapbacks (2000-2005 added, 3000-3005 removed)


def open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return con


def columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f'PRAGMA table_info("{table}")')}


def apple_time(v) -> datetime | None:
    """Seconds since 2001, or (newer sms.db) nanoseconds: anything above 1e11 is taken as nanoseconds. 0/NULL: no time."""
    if not isinstance(v, int | float) or isinstance(v, bool) or v == 0:
        return None
    if abs(v) > 1e11:
        v = v / 1e9
    try:
        t = APPLE_EPOCH + timedelta(seconds=v)
    except OverflowError:
        return None
    return t if 1990 <= t.year <= 2100 else None


def _sel(con: sqlite3.Connection, table: str, names: list[str], alias: str = "t") -> str:
    have = columns(con, table)
    return ", ".join(f"{alias}.{n} AS {n}" if n in have else f"NULL AS {n}" for n in names)


def body_text(blob: bytes | None) -> str | None:
    """The text of a message whose `text` column is empty: newer iOS keeps it only in `attributedBody`, an NSArchiver
    typedstream. The string follows the `NSString` class marker after a `+` tag and a length (one byte, or 0x81 plus
    two bytes little-endian). Not a full decoder: None when the layout is not recognised."""
    if not blob:
        return None
    i = blob.find(b"NSString")
    if i < 0:
        return None
    j = blob.find(b"+", i + 8, i + 24)
    if j < 0 or j + 1 >= len(blob):
        return None
    n, k = blob[j + 1], j + 2
    if n == 0x81:
        n, k = int.from_bytes(blob[k : k + 2], "little"), k + 2
    elif n == 0x82:
        n, k = int.from_bytes(blob[k : k + 4], "little"), k + 4
    if n <= 0 or k + n > len(blob):
        return None
    return blob[k : k + n].decode("utf-8", "replace") or None


def handles(con: sqlite3.Connection) -> Iterator[dict]:
    if "id" not in columns(con, "handle"):
        return
    for r in con.execute(
        f"SELECT t.ROWID AS row_id, t.id AS id, {_sel(con, 'handle', ['service', 'country'])} FROM handle t"
    ):
        yield dict(row_id=r["row_id"], address=r["id"], service=r["service"], country=r["country"])


def chats(con: sqlite3.Connection) -> Iterator[dict]:
    if "guid" not in columns(con, "chat"):
        return
    members: dict[int, int] = {}
    if columns(con, "chat_handle_join"):
        members = dict(con.execute("SELECT chat_id, COUNT(*) FROM chat_handle_join GROUP BY chat_id").fetchall())
    sel = _sel(con, "chat", ["chat_identifier", "service_name", "display_name", "style"])
    for r in con.execute(f"SELECT t.ROWID AS row_id, t.guid AS guid, {sel} FROM chat t"):
        n = members.get(r["row_id"], 0)
        yield dict(
            row_id=r["row_id"],
            guid=r["guid"],
            identifier=r["chat_identifier"],
            service=r["service_name"],
            display_name=r["display_name"] or None,
            is_group=r["style"] == 43 or n > 1,  # style 43 is a group chat, 45 a one-to-one
            members=n,
        )


def messages(con: sqlite3.Connection) -> Iterator[dict]:
    if not {"guid", "date"} <= columns(con, "message"):
        raise ValueError("no `message` table: not an sms.db this loader understands")
    cols = [
        "text", "attributedBody", "subject", "handle_id", "service", "is_from_me", "date", "date_read",
        "date_delivered", "cache_has_attachments", "associated_message_type", "associated_message_guid",
        "item_type", "is_system_message",
    ]  # fmt: skip
    chat_of: dict[int, int] = {}
    if columns(con, "chat_message_join"):
        chat_of = dict(con.execute("SELECT message_id, chat_id FROM chat_message_join").fetchall())
    addr = {r[0]: r[1] for r in con.execute("SELECT ROWID, id FROM handle")} if columns(con, "handle") else {}
    for r in con.execute(
        f"SELECT t.ROWID AS row_id, t.guid AS guid, {_sel(con, 'message', cols)} FROM message t ORDER BY t.ROWID"
    ):
        assoc = r["associated_message_type"] or 0
        text = r["text"] or body_text(r["attributedBody"])
        text = (
            text.replace("￼", "").strip() or None if text else None
        )  # the object-replacement char marks an attachment
        if REACTION_MIN <= assoc <= REACTION_MAX:
            kind = "reaction"
        elif r["is_system_message"] or (r["item_type"] or 0) not in (0, None):
            kind = "system"
        elif text is None and r["cache_has_attachments"]:
            kind = "attachment"
        else:
            kind = "text"
        yield dict(
            row_id=r["row_id"],
            guid=r["guid"],
            chat_row=chat_of.get(r["row_id"]),
            handle=addr.get(r["handle_id"]) if r["handle_id"] else None,
            from_me=bool(r["is_from_me"]),
            at=apple_time(r["date"]),
            read_at=apple_time(r["date_read"]),
            delivered_at=apple_time(r["date_delivered"]),
            service=r["service"],
            text=text,
            subject=r["subject"] or None,
            kind=kind,
            has_attachments=bool(r["cache_has_attachments"]),
            associated_type=assoc or None,
            associated_guid=r["associated_message_guid"] or None,
            item_type=r["item_type"],
        )


def attachments(con: sqlite3.Connection) -> Iterator[dict]:
    if "guid" not in columns(con, "attachment"):
        return
    owner: dict[int, int] = {}
    if columns(con, "message_attachment_join"):
        owner = {a: m for m, a in con.execute("SELECT message_id, attachment_id FROM message_attachment_join")}
    sel = _sel(con, "attachment", ["filename", "mime_type", "uti", "transfer_name", "total_bytes", "created_date"])
    for r in con.execute(f"SELECT t.ROWID AS row_id, t.guid AS guid, {sel} FROM attachment t"):
        fn = r["filename"] or ""
        yield dict(
            row_id=r["row_id"],
            message_row=owner.get(r["row_id"]),
            guid=r["guid"],
            name=r["transfer_name"] or (fn.rsplit("/", 1)[-1] or None),
            mime=r["mime_type"],
            uti=r["uti"],
            size=r["total_bytes"] if isinstance(r["total_bytes"], int) and r["total_bytes"] >= 0 else None,
            created_at=apple_time(r["created_date"]),
            backup_path=fn.replace("~/", "", 1) if fn.startswith("~/") else (fn or None),
        )


def contacts(con: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """(people, their values): phones, e-mails, addresses, URLs, dates and profiles, with their labels."""
    if "First" not in columns(con, "ABPerson"):
        raise ValueError("no `ABPerson` table: not an AddressBook database this loader understands")
    sel = _sel(
        con,
        "ABPerson",
        ["First", "Middle", "Last", "Nickname", "Organization", "Department", "JobTitle", "Birthday", "Note", "DisplayName", "CreationDate", "ModificationDate"],
    )  # fmt: skip
    people = [
        dict(
            row_id=r["ROWID"],
            display_name=r["DisplayName"],
            first=r["First"],
            middle=r["Middle"],
            last=r["Last"],
            nickname=r["Nickname"],
            organization=r["Organization"],
            department=r["Department"],
            job_title=r["JobTitle"],
            birthday=r["Birthday"],
            note=r["Note"],
            created_at=apple_time(r["CreationDate"]),
            modified_at=apple_time(r["ModificationDate"]),
        )
        for r in con.execute(f"SELECT t.ROWID AS ROWID, {sel} FROM ABPerson t")
    ]
    labels = {r[0]: r[1] for r in con.execute("SELECT ROWID, value FROM ABMultiValueLabel")}
    values = []
    for r in con.execute("SELECT UID, record_id, property, label, value FROM ABMultiValue WHERE record_id IS NOT NULL"):
        lab = labels.get(r["label"])
        if lab and lab.startswith("_$!<") and lab.endswith(">!$_"):
            lab = lab[4:-4]  # Apple's built-in labels: _$!<Mobile>!$_
        values.append(
            dict(row_id=r["UID"], contact_row=r["record_id"], kind=PROPERTIES.get(r["property"], "other"), property=r["property"], label=lab, value=r["value"])
        )  # fmt: skip
    return people, values


def calendars(con: sqlite3.Connection) -> Iterator[dict]:
    if "title" not in columns(con, "Calendar"):
        return
    sel = _sel(con, "Calendar", ["title", "type", "color", "store_id"])
    for r in con.execute(f"SELECT t.ROWID AS row_id, {sel} FROM Calendar t"):
        yield dict(row_id=r["row_id"], title=r["title"], type=r["type"], color=r["color"], store_id=r["store_id"])


def events(con: sqlite3.Connection) -> Iterator[dict]:
    if "summary" not in columns(con, "CalendarItem"):
        raise ValueError("no `CalendarItem` table: not a Calendar database this loader understands")
    sel = _sel(
        con,
        "CalendarItem",
        ["summary", "description", "location_id", "start_date", "end_date", "start_tz", "all_day", "url", "status", "entity_type", "has_recurrences", "UUID", "calendar_id", "creation_date", "last_modified"],
    )  # fmt: skip
    place = {r[0]: r[1] for r in con.execute("SELECT ROWID, title FROM Location")} if columns(con, "Location") else {}
    for r in con.execute(f"SELECT t.ROWID AS row_id, {sel} FROM CalendarItem t ORDER BY t.ROWID"):
        tz = r["start_tz"] if r["start_tz"] and r["start_tz"] != "_float" else None
        yield dict(
            row_id=r["row_id"],
            calendar_row=r["calendar_id"],
            summary=r["summary"],
            description=r["description"] or None,
            location=place.get(r["location_id"]) or None,
            start_at=apple_time(r["start_date"]),
            end_at=apple_time(r["end_date"]),
            all_day=bool(r["all_day"]),
            timezone=tz,
            url=r["url"] or None,
            status=r["status"],
            entity_type=r["entity_type"],
            has_recurrences=bool(r["has_recurrences"]),
            uid=r["UUID"],
            created_at=apple_time(r["creation_date"]),
            modified_at=apple_time(r["last_modified"]),
        )


def calls(con: sqlite3.Connection) -> Iterator[dict]:
    if "ZDATE" not in columns(con, "ZCALLRECORD"):
        raise ValueError("no `ZCALLRECORD` table: not a call history database this loader understands")
    sel = _sel(
        con,
        "ZCALLRECORD",
        ["ZDATE", "ZDURATION", "ZADDRESS", "ZNAME", "ZORIGINATED", "ZANSWERED", "ZCALLTYPE", "ZSERVICE_PROVIDER", "ZISO_COUNTRY_CODE", "ZUNIQUE_ID"],
    )  # fmt: skip
    for r in con.execute(f"SELECT t.Z_PK AS row_id, {sel} FROM ZCALLRECORD t ORDER BY t.Z_PK"):
        addr = r["ZADDRESS"]
        yield dict(
            row_id=r["row_id"],
            at=apple_time(r["ZDATE"]),
            seconds=r["ZDURATION"],
            address=addr.decode("utf-8", "replace") if isinstance(addr, bytes) else addr,
            name=r["ZNAME"] or None,
            outgoing=bool(r["ZORIGINATED"]),
            answered=bool(r["ZANSWERED"]),
            call_type=r["ZCALLTYPE"],
            service_provider=r["ZSERVICE_PROVIDER"],
            country=r["ZISO_COUNTRY_CODE"],
            unique_id=r["ZUNIQUE_ID"],
        )
