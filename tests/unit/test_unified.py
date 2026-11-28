"""`unified.messages_all`: a view over the platform schemas, tested on a throwaway Postgres (it is Postgres only) with synthetic rows."""

import pytest
from sqlalchemy import create_engine, text
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("unified")

PLATFORMS = ("whatsapp", "iphone", "facebook", "instagram", "googlechat")


def whatsapp_tables(eng):
    """WhatsApp's tables the view reads, straight from its models: its migrations need pgvector (the `windows` table), which a plain test server lacks."""
    from strata_takeout.whatsapp import models

    with eng.begin() as c:
        c.execute(text("CREATE SCHEMA IF NOT EXISTS whatsapp"))
    wa = create_engine(eng.url, connect_args={"options": "-csearch_path=whatsapp"})
    try:
        models.Base.metadata.create_all(
            wa, tables=[models.Base.metadata.tables[t] for t in ("accounts", "chats", "contacts", "messages")]
        )
    finally:
        wa.dispose()


def gmail_tables(eng):
    """Gmail's tables the view reads, straight from its models: its migrations need pgvector (the `chunks` table), which a plain test server lacks."""
    from strata_takeout.gmail import models

    with eng.begin() as c:
        c.execute(text("CREATE SCHEMA IF NOT EXISTS gmail"))
    gm = create_engine(eng.url, connect_args={"options": "-csearch_path=gmail"})
    try:
        models.Base.metadata.create_all(gm, tables=[models.Base.metadata.tables[t] for t in ("accounts", "messages")])
    finally:
        gm.dispose()


def migrate(url, apps):
    eng = create_engine(url)
    for a in apps:
        if a == "whatsapp":
            whatsapp_tables(eng)
        elif a == "gmail":
            gmail_tables(eng)
        else:
            Project.load(view.__file__, a).upgrade(eng)
    return eng


def fill(c):
    for acct in ("main",):
        for s in PLATFORMS:
            c.execute(text(f"INSERT INTO {s}.accounts (id, label) VALUES (:a, 'x')"), {"a": acct})
    c.execute(
        text(
            "INSERT INTO whatsapp.chats (account, source, jid, subject, is_group, message_count) VALUES ('main','db','g@g','Club',true,0)"
        )
    )
    c.execute(
        text("INSERT INTO whatsapp.contacts (account, source, jid, display_name) VALUES ('main','db','a@s','Ann')")
    )
    c.execute(
        text(
            "INSERT INTO whatsapp.messages (account, source, row_id, chat_jid, from_me, sender_jid, at, kind, text, media_mime, starred) VALUES "
            "('main','db',1,'g@g',false,'a@s','2020-01-01T10:00:00+00','text','hello',NULL,false),"
            "('main','db',2,'g@g',true,NULL,'2020-01-01T11:00:00+00','image',NULL,'image/jpeg',false)"
        )
    )
    for s in ("facebook", "instagram"):
        c.execute(
            text(
                f"INSERT INTO {s}.threads (account, source, thread_id, title, participants) VALUES ('main','m','t1','Group',2)"
            )
        )
        c.execute(
            text(
                f"INSERT INTO {s}.messages (account, source, ext_id, kind, audience, thread_id, at, author, body, unsent) VALUES "
                "('main','m','e1','chat','thread','t1','2021-01-01T10:00:00+00','Bob','hi',false),"
                "('main','m','e2','post','timeline',NULL,'2021-01-02T10:00:00+00','Bob','my post',false)"
            )
        )
        c.execute(
            text(
                f"INSERT INTO {s}.attachments (message_id, seq, kind) SELECT id, 0, 'photo' FROM {s}.messages WHERE ext_id = 'e1'"
            )
        )
    c.execute(
        text(
            "INSERT INTO iphone.chats (account, row_id, guid, identifier, is_group, members) VALUES ('main',1,'g1','+100',false,1)"
        )
    )
    c.execute(
        text(
            "INSERT INTO iphone.messages (account, row_id, guid, chat_row, handle, from_me, at, kind, has_attachments) VALUES "
            "('main',1,'m1',1,'+100',false,'2023-01-01T10:00:00+00','text',false)"
        )
    )
    c.execute(text("UPDATE iphone.messages SET text = 'sms hi'"))
    c.execute(
        text(
            "INSERT INTO googlechat.conversations (account, source, ext_id, kind, name, participants, n_messages) VALUES ('main','takeout','DM x','dm',NULL,2,1)"
        )
    )
    c.execute(
        text(
            "INSERT INTO googlechat.messages (account, source, ext_id, conversation_id, kind, sender_name, at, text, has_attachment) "
            "SELECT 'main','takeout','g1', id, 'message','Cy','2022-01-01T10:00:00+00','yo',true FROM googlechat.conversations"
        )
    )


def test_view_unions_every_platform():
    with scratch_database(True) as url:
        eng = migrate(url, (*PLATFORMS, "unified"))
        try:
            with eng.begin() as c:
                fill(c)
                assert view.present(c) == list(PLATFORMS)
            with eng.connect() as c:
                rows = (
                    c.execute(text(f"SELECT {view.COLUMNS} FROM unified.messages_all ORDER BY at, platform"))
                    .mappings()
                    .all()
                )
                assert [
                    (r["platform"], r["conversation_name"], r["sender"], r["text"], r["kind"], r["has_attachment"])
                    for r in rows
                ] == [
                    ("whatsapp", "Club", "Ann", "hello", "text", False),
                    ("whatsapp", "Club", "me", None, "image", True),
                    ("facebook", "Group", "Bob", "hi", "chat", True),
                    ("instagram", "Group", "Bob", "hi", "chat", True),
                    ("facebook", None, "Bob", "my post", "post", False),
                    ("instagram", None, "Bob", "my post", "post", False),
                    ("googlechat", "DM x", "Cy", "yo", "message", True),
                    ("iphone", "+100", "+100", "sms hi", "text", False),
                ]
                assert rows[4]["conversation_id"] == "timeline:"  # a post has no thread: grouped by its audience
                # source_id joins back to the platform's own row
                got = c.execute(
                    text(
                        "SELECT m.text FROM unified.messages_all v JOIN googlechat.messages m ON m.id::text = v.source_id WHERE v.platform = 'googlechat'"
                    )
                ).scalar()
                assert got == "yo"
        finally:
            eng.dispose()


def test_view_only_covers_loaded_platforms_and_is_rebuilt():
    with scratch_database(True) as url:
        eng = migrate(url, ("googlechat", "unified"))
        try:
            with eng.connect() as c:
                assert c.execute(text("SELECT count(*) FROM unified.messages_all")).scalar() == 0
            with eng.begin() as c:
                assert view.build(c) == ["googlechat"]
            migrate(url, ("facebook",))
            with eng.begin() as c:
                assert view.build(c) == ["facebook", "googlechat"]  # a later platform joins on rebuild
        finally:
            eng.dispose()


def test_no_platform_loaded_gives_an_empty_view():
    with scratch_database(True) as url:
        eng = migrate(url, ("unified",))
        try:
            with eng.connect() as c:
                assert c.execute(text("SELECT count(*) FROM unified.messages_all")).scalar() == 0
        finally:
            eng.dispose()


def test_emails_view_over_every_mail_source():
    with scratch_database(True) as url:
        eng = migrate(url, ("gmail", "unified"))
        try:
            with eng.begin() as c:
                c.execute(text("INSERT INTO gmail.accounts (id, label) VALUES ('main','Main'), ('work','Work')"))
                c.execute(
                    text(
                        'INSERT INTO gmail.messages (account, source, "offset", size, text_bytes, attach_bytes, at, subject, from_addr, from_name, n_attachments, tier, body_text) VALUES '
                        "('main','mbox',0,10,0,0,'2020-01-01T10:00:00+00','Hi','a@x.org','Ann',0,'keep','hello'),"
                        "('work','gmvault',0,10,0,0,'2020-01-02T10:00:00+00','Re','b@x.org',NULL,2,'other',NULL),"
                        "('work','pst',5,10,0,0,'2020-01-03T10:00:00+00','Old','c@x.org','Cy',0,'other',NULL)"
                    )
                )
                assert view.build_emails(c) is True
            with eng.connect() as c:
                rows = (
                    c.execute(text(f"SELECT {view.EMAIL_COLUMNS} FROM unified.emails_all ORDER BY at")).mappings().all()
                )
                assert [
                    (r["account"], r["source"], r["sender"], r["has_attachment"], r["account_label"]) for r in rows
                ] == [
                    ("main", "mbox", "Ann", False, "Main"),
                    ("work", "gmvault", "b@x.org", True, "Work"),
                    ("work", "pst", "Cy", False, "Work"),
                ]
                got = c.execute(
                    text(
                        "SELECT m.subject FROM unified.emails_all v JOIN gmail.messages m ON m.id::text = v.source_id WHERE v.source = 'pst'"
                    )
                ).scalar()
                assert got == "Old"
        finally:
            eng.dispose()


def test_emails_view_empty_without_gmail():
    with scratch_database(True) as url:
        eng = migrate(url, ("unified",))
        try:
            with eng.begin() as c:
                assert view.build_emails(c) is False
            with eng.connect() as c:
                assert c.execute(text("SELECT count(*) FROM unified.emails_all")).scalar() == 0
        finally:
            eng.dispose()


def fill_mail(c):
    c.execute(text("INSERT INTO gmail.accounts (id, label) VALUES ('main','Main'), ('old','Old'), ('job','Job')"))
    c.execute(
        text(
            'INSERT INTO gmail.messages (account, source, "offset", size, text_bytes, attach_bytes, at, message_id, in_reply_to, subject, from_addr, from_name, to_addrs, labels, n_attachments, tier, body_text) VALUES '
            # mine, sent, with a body; the same Message-ID again in an older account without a body: one row, the one with the body
            "('old','pst',0,10,0,0,'2019-01-01T10:00:00+00','<a@x>',NULL,'Hi','Me@Example.org','Me','b@x.org','sent items',0,'keep',NULL),"
            "('main','mbox',0,10,0,0,'2019-01-01T10:00:00+00','<a@x>','<q@x>','Hi','me@example.org','Me','b@x.org','Sent,Opened',0,'keep','hello'),"
            # someone else's mail, labelled sent (a colleague's copy in a shared folder): not mine
            "('main','mbox',1,10,0,0,'2019-01-02T10:00:00+00','<b@x>',NULL,'Re','b@x.org','Bea',NULL,'Sent',0,'keep','theirs'),"
            # a name-only From: mine when labelled sent, not otherwise
            "('main','mbox',2,10,0,0,'2019-01-03T10:00:00+00','<c@x>',NULL,'Old','Me Person',NULL,NULL,'Sent',0,'keep','name only'),"
            "('main','mbox',3,10,0,0,'2019-01-04T10:00:00+00','<d@x>',NULL,'Old','Me Person',NULL,NULL,'Inbox',0,'keep','not sent'),"
            # a draft of mine: left out; a work mail of mine: in, flagged
            "('main','mbox',4,10,0,0,'2019-01-05T10:00:00+00','<e@x>',NULL,'Dr','me@example.org',NULL,NULL,'Drafts',0,'keep','draft'),"
            "('job','gmvault',0,10,0,0,'2019-01-06T10:00:00+00','<f@x>',NULL,'Wk','me@job.example',NULL,NULL,'sent,opened',1,'keep','work mail'),"
            # mine but no body (metadata-only): left out
            "('main','mbox',5,10,0,0,'2019-01-07T10:00:00+00','<g@x>',NULL,'X','me@example.org',NULL,NULL,'Sent',0,'other',NULL)"
        )
    )


IDENTITIES = """# who I am
*\taddress\tMe@Example.org
email\taddress\tme@job.example\twork
email\tname\tMe Person
googlechat\taddress\tme@job.example\twork
facebook\tname\tBob
"""


def test_parse_identities():
    rows = view.parse_identities(IDENTITIES.splitlines(keepends=True))
    assert ("*", "address", "me@example.org", False) in rows
    assert ("email", "address", "me@job.example", True) in rows
    assert len(rows) == 5
    for bad in ("email\taddress", "sms\taddress\tx", "email\tphone\tx", "email\taddress\tx\tyes"):
        with pytest.raises(ValueError):
            view.parse_identities([bad])


def test_my_writing_mail_and_chat():
    with scratch_database(True) as url:
        eng = migrate(url, (*PLATFORMS, "gmail", "unified"))
        try:
            with eng.begin() as c:
                fill(c)
                fill_mail(c)
                # a chat line of mine in a work conversation, one by someone else; a Facebook post with no author (the owner's own)
                c.execute(
                    text(
                        "INSERT INTO googlechat.messages (account, source, ext_id, conversation_id, kind, sender_name, sender_email, at, text, has_attachment) "
                        "SELECT 'main','takeout','g2', id, 'message','Me','ME@job.example','2022-01-02T10:00:00+00','mine',false FROM googlechat.conversations"
                    )
                )
                c.execute(
                    text(
                        "INSERT INTO facebook.messages (account, source, ext_id, kind, audience, at, author, body, unsent) VALUES "
                        "('main','m','e3','post','timeline','2021-01-03T10:00:00+00',NULL,'own post',false)"
                    )
                )
                c.execute(text("UPDATE whatsapp.messages SET caption = 'pic' WHERE from_me"))
                view.load_identities(c, view.parse_identities(IDENTITIES.splitlines()))
                assert view.build_my_writing(c) == [
                    "gmail",
                    "whatsapp",
                    "iphone",
                    "facebook",
                    "instagram",
                    "googlechat",
                ]
            with eng.connect() as c:
                rows = (
                    c.execute(text(f"SELECT {view.WRITING_COLUMNS} FROM unified.my_writing ORDER BY at, platform"))
                    .mappings()
                    .all()
                )
                got = [(r["platform"], r["account"], r["kind"], r["work"], r["text"]) for r in rows]
                assert got == [
                    ("email", "main", "email", False, "hello"),
                    ("email", "main", "email", False, "name only"),
                    ("email", "job", "email", True, "work mail"),
                    ("whatsapp", "main", "chat", False, "pic"),
                    ("facebook", "main", "chat", False, "hi"),
                    ("facebook", "main", "post", False, "my post"),
                    ("facebook", "main", "post", False, "own post"),
                    ("googlechat", "main", "chat", True, "mine"),
                ]
                first = rows[0]
                assert (first["in_reply_to"], first["recipients"], first["subject"]) == ("<q@x>", "b@x.org", "Hi")
                # instagram's author Bob is not an identity there (the facebook row is), iMessage line is not from_me: both out
                assert not [r for r in rows if r["platform"] in ("instagram", "iphone")]
        finally:
            eng.dispose()


def test_my_writing_without_identities_or_schemas():
    with scratch_database(True) as url:
        eng = migrate(url, ("unified",))
        try:
            with eng.begin() as c:
                assert view.build_my_writing(c) == []
            with eng.connect() as c:
                assert c.execute(text("SELECT count(*) FROM unified.my_writing")).scalar() == 0
        finally:
            eng.dispose()


def test_contacts_and_events_views_over_pim_and_the_phone_backup():
    with scratch_database(True) as url:
        eng = migrate(url, ("pim", "iphone", "unified"))
        try:
            with eng.begin() as c:
                c.execute(text("INSERT INTO pim.accounts (id) VALUES ('g')"))
                c.execute(text("INSERT INTO iphone.accounts (id) VALUES ('p')"))
                c.execute(
                    text(
                        "INSERT INTO pim.contacts (id, account, source, display_name, categories) VALUES (1,'g','vcard','Ann','Friends');"
                        "INSERT INTO pim.contact_values (contact_id, kind, value) VALUES (1,'email','ann@x.org'),(1,'email','a2@x.org'),(1,'phone','+1');"
                        "INSERT INTO pim.calendars (id, account, source, ext_id, name) VALUES (1,'g','ical','a.ics','Family');"
                        "INSERT INTO pim.events (account, source, calendar_id, summary, start_at, rrule, all_day) VALUES ('g','ical',1,'Lunch','2020-01-02T10:00:00+00','FREQ=DAILY',false);"
                        "INSERT INTO iphone.contacts (account, row_id, display_name) VALUES ('p',7,'Bob');"
                        "INSERT INTO iphone.contact_values (account, row_id, contact_row, kind, value) VALUES ('p',1,7,'phone','+44');"
                        "INSERT INTO iphone.calendars (account, row_id, title) VALUES ('p',3,'Home');"
                        "INSERT INTO iphone.events (account, row_id, calendar_row, summary, start_at, entity_type, has_recurrences, all_day) VALUES ('p',9,3,'Dentist','2020-01-03T10:00:00+00',2,false,false);"
                    )
                )
                have = view.build_pim(c)
                assert have == {"contacts": ["pim", "iphone"], "events": ["pim", "iphone"]}
            with eng.connect() as c:
                rows = (
                    c.execute(text(f"SELECT {view.CONTACT_COLUMNS} FROM unified.contacts_all ORDER BY display_name"))
                    .mappings()
                    .all()
                )
                assert [
                    (r["platform"], r["display_name"], r["emails"], r["phones"], r["categories"]) for r in rows
                ] == [
                    ("pim", "Ann", "ann@x.org, a2@x.org", "+1", "Friends"),
                    ("iphone", "Bob", None, "+44", None),
                ]
                ev = (
                    c.execute(text(f"SELECT {view.EVENT_COLUMNS} FROM unified.events_all ORDER BY start_at"))
                    .mappings()
                    .all()
                )
                assert [(r["platform"], r["calendar"], r["summary"], r["recurring"]) for r in ev] == [
                    ("pim", "Family", "Lunch", True),
                    ("iphone", "Home", "Dentist", False),
                ]
        finally:
            eng.dispose()


def test_contacts_and_events_views_empty_without_the_schemas():
    with scratch_database(True) as url:
        eng = migrate(url, ("unified",))
        try:
            with eng.begin() as c:
                assert view.build_pim(c) == {"contacts": [], "events": []}
            with eng.connect() as c:
                assert c.execute(text("SELECT count(*) FROM unified.contacts_all")).scalar() == 0
                assert c.execute(text("SELECT count(*) FROM unified.events_all")).scalar() == 0
        finally:
            eng.dispose()
