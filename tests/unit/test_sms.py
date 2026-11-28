"""SMS backup loader: synthetic backups (no real data) into the `sms` schema, and the `sms` part of unified.messages_all."""

import base64
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.sms import ingest, parse, pdu
from strata_takeout.sms.models import Message, Part, Source
from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("sms")

JPEG = b"\xff\xd8\xff\xe0fake"


def sms(address, date, type_, body, name="Ann"):
    return f'<sms protocol="0" address="{address}" date="{date}" type="{type_}" subject="null" body="{body}" read="1" date_sent="0" contact_name="{name}" />'


def mms(address, date, text_, box=1):
    data = base64.b64encode(JPEG).decode()
    return (
        f'<mms date="{date}" msg_box="{box}" address="{address}" sub="null" read="1" date_sent="0" contact_name="Bob">'
        '<parts><part seq="-1" ct="application/smil" text="&lt;smil/&gt;" />'
        f'<part seq="0" ct="image/jpeg" name="null" cl="IMG_1.jpg" data="{data}" />'
        f'<part seq="0" ct="text/plain" text="{text_}" /></parts>'
        f'<addrs><addr address="{address}" type="137" /><addr address="+440000" type="151" /></addrs></mms>'
    )


def backup(path, *items):
    path.write_text(
        f"<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>\n<smses count=\"{len(items)}\">\n"
        + "\n".join(items)
        + "\n</smses>"
    )


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "bk"
    d.mkdir()
    a, b = sms("+441", 1400000000000, 1, "hello"), sms("+441", 1400000060000, 2, "hi there")
    backup(d / "sms-20140101.xml", a, b)
    backup(
        d / "sms-20150101.xml",
        a,
        b,
        sms("07 700 900", 1420000000000, 1, "later", "Cy"),
        mms("+442", 1420000100000, "pic"),
    )
    (d / "notes.txt").write_text("not a backup")
    return d


def test_xml_reader_kinds_and_media(folder):
    got = list(parse.xml_messages(folder / "sms-20150101.xml"))
    assert [m["kind"] for m in got] == ["sms", "sms", "sms", "mms"]
    assert got[1]["from_me"] and not got[0]["from_me"]
    assert got[2]["address"] == "07700900"
    m = got[3]
    assert m["body"] == "pic" and [p["ct"] for p in m["parts"]] == [
        "image/jpeg",
        "text/plain",
    ]  # the layout part is dropped
    assert m["parts"][0]["data"] == JPEG and m["parts"][0]["name"] == "IMG_1.jpg"


def test_detect_formats(folder, tmp_path):
    assert parse.detect(folder / "sms-20140101.xml") == "xml"
    assert parse.detect(folder / "notes.txt") is None
    arc = tmp_path / "a.dat"
    arc.write_bytes(b"auto-archived Messages\x011\x01+441\x01hello\x011188422604\x01v\x01\x02")
    assert parse.detect(arc) == "archive"
    assert [(m["body"], m["from_me"], m["at"].year) for m in parse.archive_messages(arc)] == [("hello", False, 2007)]


# a SMS-DELIVER from +447700900012, "hello", sent 2009-06-06 14:05:33 +01:00
DELIVER = "0791448720003023040C9144770009002100009060604150334005E8329BFD06"


def test_pdu_deliver_and_alphanumeric():
    p = pdu.decode(DELIVER)
    assert (
        p
        and (p.direction, p.address, p.text) == ("in", "+447700900012", "hello")
        and p.at.isoformat() == "2009-06-06T13:05:33+00:00"
    )
    assert pdu.decode("zz") is None


def test_pdu_file(tmp_path):
    f = tmp_path / "SMS.dat"
    f.write_text(f"TEL,1,1,{DELIVER},06062009140533v\nTEL,1,2,junk,06062009140533v\n")
    assert parse.detect(f) == "pdu"
    assert [m["body"] for m in parse.pdu_messages(f)] == ["hello"]


def test_sync_dedupes_across_backups_and_is_idempotent(db_session, folder, tmp_path):
    media = tmp_path / "media"
    res = ingest.sync_folder(db_session, "acct", str(folder), media_dir=str(media))
    assert res == {"sms": 3, "mms": 1, "parts": 2, "files": 2}
    assert db_session.scalar(select(func.count()).select_from(Message)) == 4
    p = db_session.scalar(select(Part).where(Part.ct == "image/jpeg"))
    assert p and (media / p.path).read_bytes() == JPEG and p.name == "IMG_1.jpg"
    assert {s.source for s in db_session.scalars(select(Source))} == {"sms-20140101.xml", "sms-20150101.xml"}
    # the older backup's messages are credited to the newest file that has them
    assert {m.source for m in db_session.scalars(select(Message).where(Message.body == "hello"))} == {
        "sms-20150101.xml"
    }
    assert ingest.sync_folder(db_session, "acct", str(folder), media_dir=str(media)) is None  # unchanged
    assert ingest.sync_folder(db_session, "acct", str(folder), force=True)["sms"] == 3
    assert db_session.scalar(select(func.count()).select_from(Message)) == 4  # replaced, not doubled
    backup(folder / "sms-20160101.xml", sms("+441", 1500000000000, 1, "new"))
    os.utime(folder / "sms-20160101.xml")
    assert ingest.sync_folder(db_session, "acct", str(folder))["sms"] == 4  # a new file triggers a reload
    assert ingest.sync_folder(db_session, "other", str(folder / "empty-missing")) == {}


def test_unified_view_has_sms_rows():
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("sms", "unified"):
                Project.load(view.__file__ if app == "unified" else ingest.__file__, app).upgrade(eng)
            with eng.begin() as c:
                c.execute(text("INSERT INTO sms.accounts (id) VALUES ('a')"))
                c.execute(
                    text(
                        "INSERT INTO sms.messages (account, key, source, kind, address, contact_name, from_me, box, at, body, has_attachments, read) VALUES "
                        "('a','k1','f.xml','sms','+441','Ann',false,1,'2014-01-01T00:00:00+00','hello',false,true),"
                        "('a','k2','f.xml','mms','+441','Ann',true,2,'2014-01-01T00:01:00+00','pic',true,true)"
                    )
                )
                assert view.build(c) == ["sms"]
            with eng.connect() as c:
                rows = c.execute(
                    text(
                        "SELECT platform, conversation_name, sender, text, kind, has_attachment FROM unified.messages_all ORDER BY at"
                    )
                ).all()
            assert [tuple(r) for r in rows] == [
                ("sms", "Ann", "Ann", "hello", "sms", False),
                ("sms", "Ann", "me", "pic", "mms", True),
            ]
            with eng.begin() as c:
                assert view.build_my_writing(c) == ["sms"]
            with eng.connect() as c:
                mine = c.execute(text("SELECT platform, kind, detail, work, text FROM unified.my_writing")).all()
            assert [tuple(r) for r in mine] == [("sms", "chat", "mms", False, "pic")]  # only the owner's own line
        finally:
            eng.dispose()
