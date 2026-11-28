"""WhatsApp loader: a synthetic old-format msgstore.db/wa.db (no real data) into the `whatsapp` schema."""

import os
import sqlite3
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.whatsapp import cli, ingest, parse
from strata_takeout.whatsapp.models import Chat, Contact, Message, Participant, Source

pytestmark = pytest.mark.db_app("whatsapp")

T0 = 1_500_000_000_000  # 2017-07-14 in ms


def make_msgstore(path, rows, groups=()):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE messages (_id INTEGER PRIMARY KEY, key_remote_jid TEXT, key_from_me INTEGER, key_id TEXT,
            status INTEGER, data TEXT, timestamp INTEGER, media_mime_type TEXT, media_wa_type TEXT, media_size INTEGER,
            media_name TEXT, media_caption TEXT, media_duration INTEGER, media_hash TEXT, latitude REAL, longitude REAL,
            remote_resource TEXT, starred INTEGER);
        CREATE TABLE message_media (message_row_id INTEGER, file_path TEXT);
        CREATE TABLE chat_list (key_remote_jid TEXT, subject TEXT);
        CREATE TABLE group_participants (gjid TEXT, jid TEXT, admin INTEGER);
        """
    )
    for r in rows:
        con.execute(
            "INSERT INTO messages (_id, key_remote_jid, key_from_me, key_id, status, data, timestamp, media_wa_type,"
            " media_size, media_name, remote_resource) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            r["m"],
        )
        if r.get("path"):
            con.execute("INSERT INTO message_media VALUES (?,?)", (r["m"][0], r["path"]))
    for g in groups:
        con.execute("INSERT INTO chat_list VALUES (?,?)", (g, "Group subject"))
        con.execute("INSERT INTO group_participants VALUES (?,?,1)", (g, "p1@s.whatsapp.net"))
        con.execute("INSERT INTO group_participants VALUES (?,?,1)", (g, "p1@s.whatsapp.net"))  # duplicate row
    con.commit()
    con.close()


def make_wa(path):
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE wa_contacts (jid TEXT, number TEXT, display_name TEXT, wa_name TEXT, is_whatsapp_user INTEGER)"
    )
    con.execute("INSERT INTO wa_contacts VALUES ('a@s.whatsapp.net', '+100', 'Alice', 'al', 1)")
    con.execute("INSERT INTO wa_contacts VALUES ('a@s.whatsapp.net', '+100', 'Alice', 'al', 1)")  # a repeated jid
    con.commit()
    con.close()


ROWS = [
    dict(m=(1, "a@s.whatsapp.net", 1, "K1", 0, "hello", T0, "0", None, None, None)),
    dict(
        m=(2, "a@s.whatsapp.net", 0, "K2", 0, None, T0 + 1000, "1", 123, "IMG-1.jpg", None),
        path="Media/WhatsApp Images/IMG-1.jpg",
    ),
    dict(m=(3, "g@g.us", 0, "K3", 0, "hi group", T0 + 2000, "0", None, None, "p1@s.whatsapp.net")),
    dict(m=(4, "g@g.us", 0, "K4", 6, "subject changed", T0 + 3000, "0", None, None, None)),
    dict(
        m=(5, "a@s.whatsapp.net", 1, "K5", 0, None, 0, "3", 10**18, "VID-9.mp4", None)
    ),  # junk size, no time, file not found
]


@pytest.fixture
def backup(tmp_path):
    tree = tmp_path / "backup" / "extracted"
    tree.mkdir(parents=True)
    make_msgstore(tree / "msgstore.db", ROWS, groups=["g@g.us"])
    make_wa(tree / "wa.db")
    media = tmp_path / "media"
    (media / "sub").mkdir(parents=True)
    (media / "sub" / "IMG-1.jpg").write_bytes(b"x")
    return tmp_path / "backup", media


def test_parse_kinds_sizes_times_and_media(backup):
    tree, media = backup
    con = parse.open_ro(ingest.find_db(str(tree)))
    rows = {m["row_id"]: m for m in parse.messages(con, parse.index_media([str(media)]))}
    assert rows[1]["kind"] == "text" and rows[1]["from_me"] and rows[1]["text"] == "hello"
    assert rows[1]["at"] == datetime.fromtimestamp(T0 / 1000, UTC)
    assert rows[2]["kind"] == "image" and rows[2]["media_file"] == os.path.join("sub", "IMG-1.jpg")
    assert rows[3]["sender_jid"] == "p1@s.whatsapp.net" and rows[1]["sender_jid"] is None
    assert rows[4]["kind"] == "system"
    assert rows[5]["media_size"] is None and rows[5]["at"] is None and rows[5]["media_file"] is None


def test_unknown_database_is_refused(tmp_path):
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("CREATE TABLE other (a)")
    con.commit()
    with pytest.raises(ValueError, match="no old-format"):
        list(parse.messages(parse.open_ro(str(tmp_path / "x.db")), {}))


def test_load_is_idempotent_and_skips_unchanged(db_session, backup):
    tree, media = backup
    res = ingest.sync_account(db_session, "main", str(tree), [str(media)], "Main")
    assert res == dict(messages=5, chats=2, contacts=1, participants=1)
    db_session.flush()
    assert ingest.sync_account(db_session, "main", str(tree), [str(media)]) is None  # unchanged: skipped
    again = ingest.sync_account(db_session, "main", str(tree), [str(media)], force=True)
    assert again == res
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(Message)) == 5  # replaced, never doubled
    chat = db_session.get(Chat, ("main", ingest.SOURCE, "g@g.us"))
    assert chat.is_group and chat.subject == "Group subject" and chat.message_count == 2
    assert db_session.get(Contact, ("main", ingest.SOURCE, "a@s.whatsapp.net")).display_name == "Alice"
    assert db_session.scalar(select(func.count()).select_from(Participant)) == 1
    assert db_session.get(Source, ("main", ingest.SOURCE)).rows == 5


def test_new_media_reloads_unchanged_database(db_session, backup):
    tree, media = backup
    ingest.sync_account(db_session, "main", str(tree), [str(media)])
    db_session.flush()
    (media / "sub" / "VID-9.mp4").write_bytes(b"y")
    res = ingest.sync_account(db_session, "main", str(tree), [str(media)])
    assert res is not None
    db_session.flush()
    assert db_session.scalar(select(Message.media_file).where(Message.row_id == 5)) == os.path.join("sub", "VID-9.mp4")


def test_changed_database_replaces_rows(db_session, backup):
    tree, media = backup
    ingest.sync_account(db_session, "main", str(tree), [str(media)])
    db_session.flush()
    db = ingest.find_db(str(tree))
    con = sqlite3.connect(db)
    con.execute("DELETE FROM messages WHERE _id > 2")
    con.commit()
    con.close()
    os.utime(db, ns=(1, 2_000_000_000_000_000_000))  # a visibly newer mtime
    res = ingest.sync_account(db_session, "main", str(tree), [str(media)])
    assert res is not None and res["messages"] == 2
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(Message)) == 2


def test_no_database_under_tree(db_session, tmp_path):
    assert ingest.sync_account(db_session, "main", str(tmp_path), []) == {}


def test_settings_parsing():
    assert cli.accounts("main:Label=/a/b,other=/c") == [("main", "Label", "/a/b"), ("other", None, "/c")]
    assert cli.media("main=/m1:/m2,other=/m3") == {"main": ["/m1", "/m2"], "other": ["/m3"]}
    with pytest.raises(SystemExit):
        cli.accounts("")
    with pytest.raises(ValueError):
        cli.accounts("nonsense")
    with pytest.raises(ValueError):
        cli.media("main")


def test_zero_coordinates_survive_on_location_messages_only(tmp_path):
    db = tmp_path / "msgstore.db"
    make_msgstore(
        db,
        [
            dict(m=(1, "a@s.whatsapp.net", 0, "K1", 0, None, T0, "5", None, None, None)),
            dict(m=(2, "a@s.whatsapp.net", 0, "K2", 0, "x", T0, "0", None, None, None)),
        ],
    )
    con = sqlite3.connect(db)
    con.execute("UPDATE messages SET latitude = 0.0, longitude = 20.5")
    con.commit()
    con.close()
    rows = {m["row_id"]: m for m in parse.messages(parse.open_ro(str(db)), {})}
    assert (rows[1]["latitude"], rows[1]["longitude"]) == (0.0, 20.5)  # equator is a position
    assert (rows[2]["latitude"], rows[2]["longitude"]) == (None, 20.5)  # 0.0 on a text message is "none"


def test_moved_media_or_replaced_contacts_reload_an_unchanged_database(db_session, backup):
    tree, media = backup
    ingest.sync_account(db_session, "main", str(tree), [str(media)])
    db_session.flush()
    os.rename(media / "sub" / "IMG-1.jpg", media / "IMG-1.jpg")  # same name count, new path
    assert ingest.sync_account(db_session, "main", str(tree), [str(media)]) is not None
    db_session.flush()
    assert db_session.scalar(select(Message.media_file).where(Message.row_id == 2)) == "IMG-1.jpg"
    assert ingest.sync_account(db_session, "main", str(tree), [str(media)]) is None
    wa = ingest.find_db(str(tree), "wa.db")
    st = os.stat(wa)
    make_wa(wa + ".new")
    os.replace(wa + ".new", wa)  # same size, older mtime than msgstore.db
    os.utime(wa, ns=(st.st_atime_ns, st.st_mtime_ns - 10**9))
    assert ingest.sync_account(db_session, "main", str(tree), [str(media)]) is not None


def test_a_renamed_file_is_found_by_the_backups_content_hash(tmp_path):
    import base64
    import hashlib

    content = b"photo bytes"
    b64 = base64.b64encode(hashlib.sha256(content).digest()).decode()
    media = tmp_path / "media" / "exports"
    media.mkdir(parents=True)
    (media / "20150101-PHOTO-0001.jpg").write_bytes(content)  # another name, in a subfolder
    (media / "same-size-other-bytes.jpg").write_bytes(b"x" * len(content))
    db = tmp_path / "msgstore.db"
    make_msgstore(
        db,
        [
            dict(m=(1, "a@s.whatsapp.net", 0, "K1", 0, None, T0, "1", len(content), "IMG-gone.jpg", None)),
            dict(m=(2, "a@s.whatsapp.net", 0, "K2", 0, None, T0, "1", len(content), "IMG-other.jpg", None)),
        ],
    )
    con = sqlite3.connect(db)
    con.execute("UPDATE messages SET media_hash = ? WHERE _id = 1", (b64,))
    con.execute("UPDATE messages SET media_hash = ? WHERE _id = 2", ("not-the-hash",))
    con.commit()
    con.close()
    found = parse.index_media([str(tmp_path / "media")])
    rows = {m["row_id"]: m for m in parse.messages(parse.open_ro(str(db)), found)}
    assert rows[1]["media_file"] == os.path.join("exports", "20150101-PHOTO-0001.jpg")
    assert rows[2]["media_file"] is None  # same size is not enough


def test_signature_sees_a_moved_file_hidden_by_a_name_clash(tmp_path):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "shared.jpg").write_bytes(b"x" * (3 if d == "a" else 4))
    before = parse.index_media([str(tmp_path / "a"), str(tmp_path / "b")]).signature()
    (tmp_path / "b" / "new").mkdir()
    os.rename(tmp_path / "b" / "shared.jpg", tmp_path / "b" / "new" / "shared.jpg")  # the hidden duplicate moves
    assert parse.index_media([str(tmp_path / "a"), str(tmp_path / "b")]).signature() != before


# ---- iOS ChatStorage.sqlite (synthetic Core Data layout) ----
from strata_takeout.whatsapp import ios, ios_backup

APPLE_T = 600_000_000  # seconds since 2001-01-01: 2020-01-06


def make_chatstorage(path):
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID VARCHAR, ZPARTNERNAME VARCHAR);
        CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID VARCHAR, ZISADMIN INTEGER);
        CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZGROUPMEMBER INTEGER, ZISFROMME INTEGER,
            ZSTANZAID VARCHAR, ZMESSAGEDATE TIMESTAMP, ZMESSAGETYPE INTEGER, ZMESSAGESTATUS INTEGER, ZTEXT VARCHAR,
            ZFROMJID VARCHAR, ZSTARRED INTEGER);
        CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMESSAGE INTEGER, ZMEDIALOCALPATH VARCHAR, ZFILESIZE INTEGER,
            ZMOVIEDURATION INTEGER, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZTITLE VARCHAR, ZVCARDNAME VARCHAR);
        CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID VARCHAR, ZPUSHNAME VARCHAR);
        INSERT INTO ZWACHATSESSION VALUES (1, 'a@s.whatsapp.net', 'Alice'), (2, 'g@g.us', 'Group subject');
        INSERT INTO ZWAGROUPMEMBER VALUES (1, 2, 'p1@s.whatsapp.net', 1);
        INSERT INTO ZWAMESSAGE VALUES (1, 1, NULL, 1, 'K1', 600000000, 0, 8, 'hello', NULL, 0);
        INSERT INTO ZWAMESSAGE VALUES (2, 1, NULL, 0, 'K2', 600000060, 1, 0, 'a caption', 'a@s.whatsapp.net', 1);
        INSERT INTO ZWAMESSAGE VALUES (3, 2, 1, 0, 'K3', 600000120, 0, 0, 'group hi', 'g@g.us', 0);
        INSERT INTO ZWAMESSAGE VALUES (4, 2, NULL, 0, 'K4', 600000180, 5, 0, NULL, 'g@g.us', 0);
        INSERT INTO ZWAMESSAGE VALUES (5, 1, NULL, 0, 'K5', 1e15, 99, 0, NULL, NULL, 0);
        INSERT INTO ZWAMEDIAITEM VALUES (1, 2, 'Media/a@s.whatsapp.net/c/e/pic-1.jpg', 10, NULL, NULL, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (2, 2, 'Media/a@s.whatsapp.net/c/e/pic-1.jpg', 10, NULL, NULL, NULL, NULL, NULL);
        INSERT INTO ZWAMEDIAITEM VALUES (3, 4, NULL, NULL, NULL, 0.0, 0.0, NULL, NULL);
        INSERT INTO ZWAPROFILEPUSHNAME VALUES (1, 'a@s.whatsapp.net', 'al'), (2, 'p1@s.whatsapp.net', 'pee');
        """
    )
    con.commit()
    con.close()


def test_ios_parse_kinds_senders_captions_media(tmp_path):
    db = tmp_path / "ChatStorage.sqlite"
    make_chatstorage(db)
    con = parse.open_ro(str(db))
    rows = {m["row_id"]: m for m in ios.messages(con, {"pic-1.jpg": "Message/Media/x/pic-1.jpg"})}
    assert len(rows) == 5  # the message with two media rows loads once
    assert rows[1]["kind"] == "text" and rows[1]["from_me"] and rows[1]["text"] == "hello" and rows[1]["status"] == 8
    assert rows[1]["at"] == datetime(2001, 1, 1, tzinfo=UTC) + (
        datetime.fromtimestamp(APPLE_T, UTC) - datetime.fromtimestamp(0, UTC)
    )
    assert rows[2]["kind"] == "image" and rows[2]["caption"] == "a caption" and rows[2]["text"] is None
    assert (
        rows[2]["media_file"] == "Message/Media/x/pic-1.jpg"
        and rows[2]["media_mime"] == "image/jpeg"
        and rows[2]["starred"]
    )
    assert rows[3]["sender_jid"] == "p1@s.whatsapp.net" and rows[1]["sender_jid"] is None
    assert rows[4]["kind"] == "location" and rows[4]["latitude"] == 0.0  # a real 0,0 only on a location message
    assert rows[5]["kind"] == "other" and rows[5]["type_code"] == 99 and rows[5]["at"] is None
    assert ios.subjects(con) == {"g@g.us": "Group subject"}
    assert ios.participants(con) == [dict(group_jid="g@g.us", jid="p1@s.whatsapp.net", is_admin=True)]
    names = {c["jid"]: c for c in ios.contacts(con)}
    assert names["a@s.whatsapp.net"]["display_name"] == "Alice" and names["a@s.whatsapp.net"]["wa_name"] == "al"
    assert names["p1@s.whatsapp.net"]["display_name"] is None


def test_ios_unknown_database_is_refused(tmp_path):
    con = sqlite3.connect(tmp_path / "x.db")
    con.execute("CREATE TABLE other (a)")
    con.commit()
    with pytest.raises(ValueError, match="ChatStorage"):
        list(ios.messages(parse.open_ro(str(tmp_path / "x.db")), {}))


class FakeBackup:
    """Stands in for iphone_backup_decrypt: copies a prepared database instead of decrypting."""

    def __init__(self, src, media_files=()):
        self.src, self.media_files, self.media_calls = src, media_files, 0

    def extract_file(self, *, relative_path, domain_like, output_filename):
        assert relative_path == "ChatStorage.sqlite" and domain_like == ios_backup.DOMAIN
        with open(self.src, "rb") as f, open(output_filename, "wb") as o:
            o.write(f.read())

    def extract_files(self, *, relative_paths_like, domain_like, output_folder, preserve_folders, incremental):
        self.media_calls += 1
        assert preserve_folders and incremental and relative_paths_like == ios_backup.MEDIA
        for rel in self.media_files:
            p = os.path.join(output_folder, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(b"x")
        return len(self.media_files)


def test_sync_ios_loads_skips_unchanged_and_reloads(db_session, tmp_path, monkeypatch):
    src = tmp_path / "src.sqlite"
    make_chatstorage(src)
    bk = tmp_path / "bk"
    bk.mkdir()
    for n in ("Manifest.db", "Manifest.plist", "Status.plist"):
        (bk / n).write_bytes(b"1")
    fake = FakeBackup(str(src), ["Message/Media/a@s.whatsapp.net/c/e/pic-1.jpg"])

    def open_backup(path, password):  # decrypting takes minutes: the fingerprint's read transaction has ended by then
        assert not db_session.in_transaction()
        return fake

    monkeypatch.setattr(ios_backup, "open_backup", open_backup)
    args = (db_session, "me", str(bk), "pw", str(tmp_path / "media"), str(tmp_path / "work"))
    res = ingest.sync_ios(*args, label="Me")
    assert res == dict(messages=5, chats=2, contacts=2, participants=1, media_extracted=1)
    db_session.flush()
    m = db_session.scalar(select(Message).where(Message.row_id == 2))
    assert m.media_file == os.path.join("Message", "Media", "a@s.whatsapp.net", "c", "e", "pic-1.jpg")
    assert db_session.get(Source, ("me", ingest.IOS_SOURCE)).rows == 5
    assert ingest.sync_ios(*args) is None  # unchanged backup: skipped, nothing decrypted again
    assert fake.media_calls == 1
    (bk / "Status.plist").write_bytes(b"22")  # the phone was backed up again
    assert ingest.sync_ios(*args)["messages"] == 5
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(Message)) == 5  # replaced, never doubled


def test_sync_ios_not_a_backup_and_no_whatsapp(db_session, tmp_path, monkeypatch):
    assert ingest.sync_ios(db_session, "me", str(tmp_path), "pw", None, str(tmp_path / "w")) == {}
    (tmp_path / "Manifest.db").write_bytes(b"1")
    (tmp_path / "Manifest.plist").write_bytes(b"1")
    monkeypatch.setattr(
        ios_backup,
        "open_backup",
        lambda p, pw: type(
            "B", (), {"extract_file": staticmethod(lambda **k: (_ for _ in ()).throw(FileNotFoundError()))}
        )(),
    )
    assert ingest.sync_ios(db_session, "me", str(tmp_path), "pw", None, str(tmp_path / "w")) == {}


def test_ios_password_sources(tmp_path, monkeypatch):
    class A:
        password_file = None
        password_env = "TEST_IOS_PW"

    monkeypatch.delenv("TEST_IOS_PW", raising=False)
    with pytest.raises(SystemExit):
        cli._password(A())
    monkeypatch.setenv("TEST_IOS_PW", "from-env")
    assert cli._password(A()) == "from-env"
    f = tmp_path / "pw"
    f.write_text("from-file\nignored\n")
    A.password_file = str(f)
    assert cli._password(A()) == "from-file"
