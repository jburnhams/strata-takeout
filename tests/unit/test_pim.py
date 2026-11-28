"""Contacts and calendars into schema `pim`: vCard and iCalendar readers, the loader and the Outlook path (a fake `readpst` writes .vcf/.ics folders). Synthetic data only."""

import stat
import sys
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from strata_takeout.pim import ics, ingest, vcf
from strata_takeout.pim.models import Attendee, Calendar, Contact, ContactValue, Event, Source

pytestmark = pytest.mark.db_app("pim")

CARDS = """BEGIN:VCARD
VERSION:3.0
FN:Ann Example
N:Example;Ann;Q;Dr;
NICKNAME:Annie
ORG:Acme;Research
TITLE:Chief
EMAIL;TYPE=INTERNET,HOME:ann@example.org
item1.EMAIL:ann@work.example.org
item1.X-ABLabel:_$!<Work>!$_
TEL;TYPE=CELL:+44 7000 000001
ADR;TYPE=HOME:;;1 High St;Town;;AB1 2CD;UK
BDAY:1980-02-03
NOTE:Met at a\\, conference\\nlater
CATEGORIES:Friends,Family
REV:20200102T030405Z
UID:uid-1
X-CUSTOM:odd value
END:VCARD
BEGIN:VCARD
VERSION:3.0
EMAIL:only@example.org
END:VCARD
"""

ICS = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-CALNAME:Family
X-WR-TIMEZONE:Europe/London
BEGIN:VEVENT
UID:e1
SUMMARY:Lunch\\, with Ann
DESCRIPTION:Line one\\nline two
LOCATION:Cafe
DTSTART;TZID=Europe/London:20200701T120000
DTEND;TZID=Europe/London:20200701T130000
RRULE:FREQ=WEEKLY;COUNT=3
EXDATE:20200708T110000Z
STATUS:CONFIRMED
TRANSP:OPAQUE
SEQUENCE:2
CREATED:20200601T000000Z
ORGANIZER;CN=Bob:mailto:bob@example.org
ATTENDEE;CN=Ann;ROLE=REQ-PARTICIPANT;PARTSTAT=ACCEPTED:mailto:ann@example.org
ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:cy@example.org
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:e2
SUMMARY:Holiday
DTSTART;VALUE=DATE:20200801
DTEND;VALUE=DATE:20200808
END:VEVENT
BEGIN:VEVENT
UID:e3
SUMMARY:Floating
DTSTART:20200901T090000
RECURRENCE-ID:20200901T090000
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def tree(tmp_path):
    t = tmp_path / "export"
    (t / "Contacts" / "All").mkdir(parents=True)
    (t / "Contacts" / "Friends").mkdir()
    (t / "Contacts" / "All" / "All.vcf").write_text(CARDS)
    (t / "Contacts" / "Friends" / "Friends.vcf").write_text(
        CARDS.split("BEGIN:VCARD", 2)[1].join(["BEGIN:VCARD", ""])
    )  # Ann again, in a group folder
    (t / "Calendar").mkdir()
    (t / "Calendar" / "family.ics").write_text(ICS)
    return t


def test_vcard_fields(tree):
    ann, anon = list(vcf.contacts(str(tree / "Contacts" / "All" / "All.vcf")))
    assert (ann["display_name"], ann["first"], ann["middle"], ann["last"], ann["prefix"]) == (
        "Ann Example",
        "Ann",
        "Q",
        "Example",
        "Dr",
    )
    assert (ann["nickname"], ann["organization"], ann["job_title"], ann["birthday"], ann["ext_id"]) == (
        "Annie",
        "Acme / Research",
        "Chief",
        "1980-02-03",
        "uid-1",
    )
    assert ann["note"] == "Met at a, conference\nlater" and ann["categories"] == "Friends,Family"
    assert ann["modified_at"] == datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert [(v["kind"], v["value"], v["label"]) for v in ann["values"]] == [
        ("email", "ann@example.org", "home"),
        ("email", "ann@work.example.org", "work"),
        ("phone", "+44 7000 000001", "cell"),
        ("address", "1 High St, Town, AB1 2CD, UK", "home"),
    ]
    assert ann["raw"]["extra"] == {"X-CUSTOM": "odd value"} and "FN:Ann Example" in ann["raw"]["vcard"]
    assert anon["display_name"] == "only@example.org"  # no name: the first value stands in


def test_ics_fields(tree):
    e1, e2, e3 = list(ics.calendar(str(tree / "Calendar" / "family.ics")))
    assert (e1["summary"], e1["description"], e1["location"], e1["tz"]) == (
        "Lunch, with Ann",
        "Line one\nline two",
        "Cafe",
        "Europe/London",
    )
    assert e1["start_at"] == datetime(2020, 7, 1, 11, 0, tzinfo=UTC) and e1["end_at"] == datetime(
        2020, 7, 1, 12, 0, tzinfo=UTC
    )  # BST -> UTC
    assert (e1["rrule"], e1["exdates"], e1["status"], e1["transparency"], e1["sequence"], e1["organizer"]) == (
        "FREQ=WEEKLY;COUNT=3",
        "20200708T110000Z",
        "confirmed",
        "opaque",
        2,
        "bob@example.org",
    )
    assert [(a["address"], a["name"], a["role"], a["response"]) for a in e1["attendees"]] == [
        ("ann@example.org", "Ann", "req-participant", "accepted"),
        ("cy@example.org", None, None, "needs-action"),
    ]
    assert (
        "VALARM" in e1["raw"]["ics"] and "TRIGGER:-PT15M" in e1["raw"]["ics"]
    )  # alarms stay in the raw text, not in the typed columns
    assert e2["all_day"] and e2["start_at"] == datetime(2020, 8, 1, tzinfo=UTC) and e2["calendar_name"] == "Family"
    assert e3["recurrence_id"] == "20200901T090000" and e3["start_at"] == datetime(
        2020, 9, 1, 8, 0, tzinfo=UTC
    )  # floating: the calendar's zone (BST)


def test_load_dedupes_group_folders_and_is_idempotent(db_session, tree):
    res = ingest.sync(db_session, "g", str(tree), "Google")
    assert res == {"vcard": 2, "ical": 3}  # Ann in two folders counts once
    db_session.flush()
    ann = db_session.scalar(select(Contact).where(Contact.ext_id == "uid-1"))
    assert set(ann.categories.split(",")) == {"Friends", "Family"} and ann.raw["vcard"].startswith("BEGIN:VCARD")
    assert (
        db_session.scalar(select(func.count()).select_from(ContactValue).where(ContactValue.contact_id == ann.id)) == 4
    )
    cal = db_session.scalar(select(Calendar))
    assert (cal.name, cal.timezone, cal.ext_id) == ("Family", "Europe/London", "Calendar/family.ics")
    assert db_session.scalar(select(func.count()).select_from(Attendee)) == 2
    assert ingest.sync(db_session, "g", str(tree)) == {"vcard": None, "ical": None}
    assert ingest.sync(db_session, "g", str(tree), force=True) == {"vcard": 2, "ical": 3}
    db_session.flush()
    assert (
        db_session.scalar(select(func.count()).select_from(Contact)) == 2
        and db_session.scalar(select(func.count()).select_from(Event)) == 3
    )
    assert db_session.get(Source, ("g", "ical")).rows == 3


FAKE = """#!{py}
import os, sys
out = sys.argv[sys.argv.index("-o") + 1]
if "-cv" not in sys.argv or "-e" not in sys.argv:  # without -e readpst writes mbox-style files, not one .vcf/.ics per item
    sys.exit(3)
for d, name, text in {files!r}:
    os.makedirs(os.path.join(out, "Store", d), exist_ok=True)
    open(os.path.join(out, "Store", d, name), "w").write(text)
"""


def test_a_pst_is_read_through_readpst(db_session, tmp_path):
    exe = tmp_path / "readpst"
    exe.write_text(FAKE.format(py=sys.executable, files=[("Contacts", "1.vcf", CARDS), ("Calendar", "1.ics", ICS)]))
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    pst = tmp_path / "old.pst"
    pst.write_bytes(b"fake")
    assert ingest.sync(db_session, "o", str(pst), None, workdir=str(tmp_path), readpst=str(exe)) == {"pst": 5}
    db_session.flush()
    cal = db_session.scalar(select(Calendar))
    assert (
        cal.source == "pst"
        and cal.name == "Family"
        and db_session.scalar(select(func.count()).select_from(Contact)) == 2
    )
    assert ingest.sync(db_session, "o", str(pst), None, workdir=str(tmp_path), readpst=str(exe)) == {"pst": None}
    with pytest.raises(SystemExit, match="readpst"):
        ingest.sync(db_session, "o", str(pst), None, force=True, readpst="no-such-readpst")
