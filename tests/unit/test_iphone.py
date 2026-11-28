"""iPhone backup loader (messages, contacts, calendar, calls): synthetic databases only, into the `iphone` schema."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.iphone import cli, ingest, parse
from strata_takeout.iphone.models import Attachment, Call, Contact, ContactValue, Event, Message, Source
from strata_takeout.whatsapp import ios_backup

pytestmark = pytest.mark.db_app("iphone")


def typedstream(text: str) -> bytes:
    b = text.encode()
    n = bytes([len(b)]) if len(b) < 0x80 else b"\x81" + len(b).to_bytes(2, "little")
    return (
        b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+"
        + n
        + b
    )


def make_sms(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, country TEXT, service TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, guid TEXT, style INTEGER, chat_identifier TEXT, service_name TEXT, display_name TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB, subject TEXT, handle_id INTEGER,
            service TEXT, is_from_me INTEGER, date INTEGER, date_read INTEGER, date_delivered INTEGER, cache_has_attachments INTEGER,
            associated_message_type INTEGER, associated_message_guid TEXT, item_type INTEGER, is_system_message INTEGER);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, guid TEXT, created_date INTEGER, filename TEXT, uti TEXT, mime_type TEXT, transfer_name TEXT, total_bytes INTEGER);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
        INSERT INTO handle VALUES (1, '+100', 'gb', 'iMessage'), (2, '+200', 'gb', 'SMS');
        INSERT INTO chat VALUES (1, 'c1', 45, '+100', 'iMessage', NULL), (2, 'c2', 43, 'chat9', 'iMessage', 'The group');
        INSERT INTO chat_handle_join VALUES (1, 1), (2, 1), (2, 2);
        """
    )
    typed = typedstream("typed body ￼")
    rows = [
        (1, "m1", "hello", None, 1, "iMessage", 0, 600_000_000_000_000_000, 0, 0, 0, 0, None, 0, 0),  # nanoseconds
        (2, "m2", None, typed, 1, "iMessage", 1, 600_000_060, 0, 0, 0, 0, None, 0, 0),  # seconds, text only in the blob
        (3, "m3", None, None, 2, "SMS", 0, 600_000_120, 0, 0, 1, 0, None, 0, 0),  # a lone attachment
        (4, "m4", "Loved it", None, 1, "iMessage", 0, 600_000_180, 0, 0, 0, 2000, "p:0/m1", 0, 0),  # a tapback
        (5, "m5", None, None, 0, "iMessage", 1, 0, 0, 0, 0, 0, None, 1, 0),  # a system row with no date
    ]
    for r in rows:
        con.execute(
            "INSERT INTO message (ROWID, guid, text, attributedBody, handle_id, service, is_from_me, date, date_read, date_delivered,"
            " cache_has_attachments, associated_message_type, associated_message_guid, item_type, is_system_message)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            r,
        )
    con.executemany("INSERT INTO chat_message_join VALUES (?,?)", [(1, 1), (1, 2), (2, 3), (1, 4), (2, 5)])
    con.execute(
        "INSERT INTO attachment VALUES (1, 'a1', 600000120, '~/Library/SMS/Attachments/ab/01/a1/pic.jpg', 'public.jpeg', 'image/jpeg', 'pic.jpg', 12)"
    )
    con.execute("INSERT INTO message_attachment_join VALUES (3, 1)")
    con.commit()
    con.close()


def make_contacts(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, Last TEXT, DisplayName TEXT, Organization TEXT, CreationDate INTEGER, ModificationDate INTEGER);
        CREATE TABLE ABMultiValue (UID INTEGER PRIMARY KEY, record_id INTEGER, property INTEGER, identifier INTEGER, label INTEGER, value TEXT);
        CREATE TABLE ABMultiValueLabel (value TEXT);
        INSERT INTO ABPerson VALUES (1, 'Ann', 'Example', 'Ann Example', 'Org', 600000000, 600000001);
        INSERT INTO ABMultiValueLabel VALUES ('_$!<Mobile>!$_'), ('home');
        INSERT INTO ABMultiValue VALUES (1, 1, 3, 0, 1, '+100'), (2, 1, 4, 0, 2, 'a@example.com'), (3, 1, 99, 0, NULL, 'x');
        """
    )
    con.commit()
    con.close()


def make_calendar(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY, title TEXT, type TEXT, color TEXT, store_id INTEGER);
        CREATE TABLE Location (ROWID INTEGER PRIMARY KEY, title TEXT);
        CREATE TABLE CalendarItem (ROWID INTEGER PRIMARY KEY, summary TEXT, description TEXT, location_id INTEGER, start_date REAL, end_date REAL,
            start_tz TEXT, all_day INTEGER, url TEXT, status INTEGER, entity_type INTEGER, has_recurrences INTEGER, UUID TEXT, calendar_id INTEGER,
            creation_date REAL, last_modified REAL);
        INSERT INTO Calendar VALUES (1, 'Home', 'Local', '#fff', 0);
        INSERT INTO Location VALUES (1, 'The pub');
        INSERT INTO CalendarItem VALUES (1, 'Lunch', NULL, 1, 600000000.5, 600003600, 'Europe/London', 0, NULL, 0, 2, 0, 'u1', 1, 599999000, 599999500);
        INSERT INTO CalendarItem VALUES (2, 'Birthday', NULL, NULL, 600000000, 600086400, '_float', 1, NULL, 0, 2, 1, 'u2', 1, NULL, NULL);
        """
    )
    con.commit()
    con.close()


def make_calls(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, ZDATE REAL, ZDURATION REAL, ZADDRESS BLOB, ZNAME TEXT, ZORIGINATED INTEGER, ZANSWERED INTEGER,
            ZCALLTYPE INTEGER, ZSERVICE_PROVIDER TEXT, ZISO_COUNTRY_CODE TEXT, ZUNIQUE_ID TEXT);
        INSERT INTO ZCALLRECORD VALUES (1, 600000000, 61.5, CAST('+100' AS BLOB), 'Ann', 1, 1, 1, 'com.apple.Telephony', 'gb', 'U1');
        """
    )
    con.commit()
    con.close()


@pytest.fixture
def dbs(tmp_path):
    out = {}
    for name, fn in (
        ("sms", make_sms),
        ("contacts", make_contacts),
        ("calendar", make_calendar),
        ("calls", make_calls),
    ):
        out[name] = str(tmp_path / f"{name}.db")
        fn(out[name])
    return out


def test_parse_messages(dbs):
    con = parse.open_ro(dbs["sms"])
    rows = {m["row_id"]: m for m in parse.messages(con)}
    assert (
        rows[1]["text"] == "hello"
        and rows[1]["handle"] == "+100"
        and rows[1]["chat_row"] == 1
        and not rows[1]["from_me"]
    )
    assert (
        rows[2]["text"] == "typed body" and rows[2]["from_me"]
    )  # from the typedstream; the attachment marker is dropped
    t = datetime(2020, 1, 6, 10, 40, tzinfo=UTC)  # 600,000,000 s after 2001-01-01, given as nanoseconds in row 1
    assert rows[1]["at"] == t and rows[2]["at"] == t + timedelta(seconds=60)
    assert rows[3]["kind"] == "attachment" and rows[3]["has_attachments"] and rows[3]["service"] == "SMS"
    assert rows[4]["kind"] == "reaction" and rows[4]["associated_guid"] == "p:0/m1"
    assert rows[5]["kind"] == "system" and rows[5]["at"] is None
    chats = {c["row_id"]: c for c in parse.chats(con)}
    assert (
        chats[2]["is_group"]
        and chats[2]["display_name"] == "The group"
        and chats[1]["members"] == 1
        and not chats[1]["is_group"]
    )
    att = next(parse.attachments(con))
    assert (
        att["message_row"] == 3
        and att["name"] == "pic.jpg"
        and att["backup_path"] == "Library/SMS/Attachments/ab/01/a1/pic.jpg"
    )


def test_body_text_edge_cases():
    assert parse.body_text(None) is None and parse.body_text(b"nothing here") is None
    assert parse.body_text(b"NSString\x01+") is None  # cut short
    long = "x" * 300
    assert parse.body_text(typedstream(long)) == long  # a 0x81 two-byte length
    assert parse.body_text(b"NSString\x01+\x7fshort") is None  # claims more bytes than there are


def test_unknown_databases_are_refused(tmp_path):
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("CREATE TABLE other (a)")
    con.commit()
    ro = parse.open_ro(str(tmp_path / "x.db"))
    for fn in (parse.messages, parse.contacts, parse.events, parse.calls):
        with pytest.raises(ValueError, match="not a"):
            list(fn(ro)) if fn is not parse.contacts else fn(ro)
    assert list(parse.handles(ro)) == [] and list(parse.chats(ro)) == []


def test_load_is_idempotent(db_session, dbs):
    from strata_takeout.iphone.models import Account

    db_session.add(Account(id="me"))
    db_session.flush()
    res = ingest.load(db_session, "me", dbs)
    assert res == dict(chats=2, messages=5, attachments=1, contacts=1, contact_values=3, events=2, calls=1)
    db_session.flush()
    assert ingest.load(db_session, "me", dbs) == res
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(Message)) == 5  # replaced, never doubled
    kinds = {v.kind: v.label for v in db_session.scalars(select(ContactValue))}
    assert kinds == {"phone": "Mobile", "email": "home", "other": None}  # Apple's built-in label wrapper is stripped
    assert db_session.get(Contact, ("me", 1)).display_name == "Ann Example"
    ev = {e.row_id: e for e in db_session.scalars(select(Event))}
    assert (
        ev[1].location == "The pub" and ev[1].timezone == "Europe/London" and ev[2].all_day and ev[2].timezone is None
    )
    assert ev[1].start_at is not None and ev[1].start_at.microsecond == 500000
    call = db_session.get(Call, ("me", 1))
    assert call.address == "+100" and call.outgoing and call.answered and call.seconds == 61.5
    assert db_session.get(Attachment, ("me", 1)).size == 12


class FakeBackup:
    def __init__(self, dbs):
        self.dbs, self.calls = dbs, 0

    def extract_file(self, *, relative_path, domain_like, output_filename):
        self.calls += 1
        for name, (_, rel) in ingest.FILES.items():
            if rel == relative_path:
                if name == "calls":
                    raise FileNotFoundError(rel)  # a backup without call history
                with open(self.dbs[name], "rb") as f, open(output_filename, "wb") as o:
                    o.write(f.read())


def test_sync_backup_skips_unchanged_and_reloads(db_session, dbs, tmp_path, monkeypatch):
    bk = tmp_path / "bk"
    bk.mkdir()
    for n in ("Manifest.db", "Manifest.plist", "Status.plist"):
        (bk / n).write_bytes(b"1")
    fake = FakeBackup(dbs)

    def open_backup(path, pw):  # decrypting takes minutes: the fingerprint's read transaction has ended by then
        assert not db_session.in_transaction()
        return fake

    monkeypatch.setattr(ios_backup, "open_backup", open_backup)
    res = ingest.sync_backup(db_session, "me", str(bk), "pw", "Me")
    assert res is not None and res["messages"] == 5 and "calls" not in res
    db_session.flush()
    assert db_session.get(Source, ("me", ingest.SOURCE)).rows == sum(res.values())
    assert ingest.sync_backup(db_session, "me", str(bk), "pw") is None  # unchanged
    (bk / "Status.plist").write_bytes(b"22")
    assert ingest.sync_backup(db_session, "me", str(bk), "pw")["messages"] == 5
    assert ingest.sync_backup(db_session, "me", str(tmp_path), "pw") == {}  # not a backup
    monkeypatch.setattr(
        ios_backup,
        "open_backup",
        lambda path, pw: type(
            "B", (), {"extract_file": staticmethod(lambda **k: (_ for _ in ()).throw(KeyError("x")))}
        )(),
    )
    assert ingest.sync_backup(db_session, "me", str(bk), "pw", force=True) == {}  # no database in it


def test_password_sources(tmp_path, monkeypatch):
    class A:
        password_file = None
        password_env = "TEST_PHONE_PW"

    monkeypatch.delenv("TEST_PHONE_PW", raising=False)
    with pytest.raises(SystemExit):
        cli._password(A())
    monkeypatch.setenv("TEST_PHONE_PW", "e")
    assert cli._password(A()) == "e"
    f = tmp_path / "pw"
    f.write_text("file\nmore\n")
    A.password_file = str(f)
    assert cli._password(A()) == "file"
