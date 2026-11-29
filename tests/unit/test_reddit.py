"""Reddit export loader: a synthetic export folder (no real data) into the `reddit` schema, and its parts of the unified views."""

import csv
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.reddit import cli, ingest, parse
from strata_takeout.reddit.models import Account, Collection, Message, Vote
from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("reddit")

ME = "Sample-User"


def write(path, header, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


@pytest.fixture
def export(tmp_path):
    d = tmp_path / "export"
    write(
        d / "statistics.csv", ["statistic", "value"], ["account name", ME], ["export time", "2026-01-01 00:00:00 UTC"]
    )
    write(
        d / "comments.csv",
        ["id", "permalink", "date", "ip", "subreddit", "gildings", "link", "parent", "body", "media"],
        ["c1", "/r/a/comments/p1/comment/c1/", "2026-01-02 03:04:05 UTC", "192.0.2.1", "a", "0", "/r/a/comments/p1", "", "line one\nline two, with comma", ""],
        ["c2", "/r/a/comments/p1/comment/c2/", "2026-01-02 03:05:00 UTC", "", "a", "0", "/r/a/comments/p1", "c1", "reply", ""],
        ["c2", "/r/a/comments/p1/comment/c2/", "2026-01-02 03:05:00 UTC", "", "a", "0", "/r/a/comments/p1", "c1", "reply", ""],
    )  # fmt: skip
    write(
        d / "posts.csv",
        ["id", "permalink", "date", "ip", "subreddit", "gildings", "title", "url", "body"],
        ["p9", "/r/b/comments/p9/t/", "2026-02-01 10:00:00 UTC", "192.0.2.2", "b", "0", "A title", "https://example.org/v", ""],
    )  # fmt: skip
    write(
        d / "messages_archive.csv",
        ["id", "permalink", "thread_id", "date", "ip", "from", "to", "subject", "body"],
        ["m1", "", "t1", "2026-03-01", "", f"/u/{ME.lower()}", "/u/other", "Hello", "hi there"],
        ["m2", "", "t1", "2026-03-02 09:00:00 UTC", "", "other", ME, "Re: Hello", "hi back"],
    )  # fmt: skip
    write(
        d / "chat_history.csv",
        ["message_id", "created_at", "updated_at", "username", "message", "thread_parent_message_id", "channel_url", "subreddit", "channel_name", "conversation_type"],
        ["$a", "2026-04-01 08:00:00 UTC", "", f"/u/{ME}", "chat from me", "", "https://chat.example/room/1", "", "room", "direct"],
        ["$b", "2026-04-01 08:01:00 UTC", "", "/u/other", "chat from them", "$a", "https://chat.example/room/1", "", "room", "direct"],
    )  # fmt: skip
    write(
        d / "comment_votes.csv",
        ["id", "permalink", "direction"],
        ["c9", "/r/a/comments/p/trunc", "up"],
        ["c8", "", "down"],
    )
    write(d / "post_votes.csv", ["id", "permalink", "direction"], ["p7", "/r/a/comments/p7/x", "up"])
    write(
        d / "poll_votes.csv",
        ["post_id", "user_selection", "text", "image_url", "is_prediction", "stake_amount"],
        ["t3_x", "1", "Yes", "", "False", ""],
    )
    write(d / "saved_posts.csv", ["id", "permalink"], ["s1", "/r/saved/comments/s1/t"])
    write(d / "hidden_posts.csv", ["id", "permalink"], ["h1", "/r/hid/comments/h1/t"])
    write(d / "subscribed_subreddits.csv", ["subreddit"], ["a"], ["b"])
    # private files that must never be read
    write(d / "ip_logs.csv", ["date", "ip"], ["2026-01-01", "192.0.2.9"])
    write(d / "birthdate.csv", ["birthdate"], ["2000-01-01"])
    return d


def test_readers(export):
    assert parse.username(export) == ME
    assert {p.name for p in parse.files(export)}.isdisjoint({"ip_logs.csv", "birthdate.csv"})
    msgs = {(m["kind"], m["ext_id"]): m for m in parse.messages(export, ME)}
    assert (
        msgs[("comment", "c1")]["body"] == "line one\nline two, with comma"
        and msgs[("comment", "c1")]["parent_ext_id"] is None
    )
    assert msgs[("comment", "c2")]["parent_ext_id"] == "c1"
    assert (
        msgs[("comment", "c1")]["conversation_id"] == "p1"
        and parse.post_id("p2") == "p2"
        and parse.post_id(None) is None
    )
    assert all("ip" not in m["raw"] for m in msgs.values())  # the address never reaches a row
    assert msgs[("dm", "m1")]["by_owner"] and not msgs[("dm", "m2")]["by_owner"]  # /u/ prefix and case ignored
    assert str(msgs[("dm", "m1")]["at"]) == "2026-03-01 00:00:00+00:00"
    assert msgs[("chat", "$a")]["by_owner"] and not msgs[("chat", "$b")]["by_owner"]
    assert parse.when("nonsense") is None and parse.when("") is None and parse.user("/u/") is None
    assert parse.find(export.parent) == export and parse.find(export.parent / "none") is None
    assert {c["subreddit"] for c in parse.collections(export) if c["kind"] == "saved_post"} == {"saved"}


def test_sync_is_idempotent(db_session, export):
    res = ingest.sync(db_session, "acct", str(export), label="Main")
    assert res is not None
    assert res["comment"] == 2 and res["post"] == 1 and res["dm"] == 2 and res["chat"] == 2  # the repeated comment once
    assert res["vote:comment"] == 2 and res["vote:post"] == 1 and res["vote:poll"] == 1
    assert res["collection:saved_post"] == 1 and res["collection:subscribed_subreddit"] == 2
    assert db_session.get(Account, "acct").username == ME
    assert ingest.sync(db_session, "acct", str(export)) is None
    assert ingest.sync(db_session, "acct", str(export), force=True) is not None
    assert db_session.scalar(select(func.count()).select_from(Message)) == 7  # replaced, not doubled
    assert db_session.scalar(select(func.count()).select_from(Vote)) == 4
    assert db_session.scalar(select(func.count()).select_from(Collection)) == 4
    with (export / "saved_posts.csv").open("a") as f:
        f.write("s2,/r/saved/comments/s2/t\n")
    os.utime(export / "saved_posts.csv", (1, 1))
    res = ingest.sync(db_session, "acct", str(export))
    assert res is not None and res["collection:saved_post"] == 2
    assert ingest.sync(db_session, "acct", str(export / "missing")) == {}
    assert ingest.sync(db_session, "acct", str(export)) is None
    res = ingest.sync(db_session, "acct", str(export), username="other")  # a corrected name reloads without --force
    assert res is not None and db_session.scalar(select(func.count()).select_from(Message).where(Message.by_owner)) == 5


def test_cli_accounts():
    assert cli.accounts("a:Label=/x,b=/y") == [("a", "Label", "/x"), ("b", None, "/y")]
    with pytest.raises(SystemExit):
        cli.accounts("")
    with pytest.raises(ValueError):
        cli.accounts("nofolder")


def test_unified_parts(export):
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("reddit", "unified"):
                Project.load(view.__file__ if app == "unified" else ingest.__file__, app).upgrade(eng)
            from sqlalchemy.orm import Session

            rd = create_engine(url, connect_args={"options": "-csearch_path=reddit"})
            try:
                with Session(rd) as s, s.begin():
                    ingest.sync(s, "acct", str(export))
            finally:
                rd.dispose()
            with eng.begin() as c:
                assert view.build(c) == ["reddit"]
                assert view.build_my_writing(c) == ["reddit"]
            with eng.connect() as c:
                n = c.execute(
                    text("SELECT count(*), count(*) FILTER (WHERE sender = 'me') FROM unified.messages_all")
                ).one()
                mine = c.execute(text("SELECT kind, detail, text FROM unified.my_writing ORDER BY at, source_id")).all()
            assert tuple(n) == (7, 5)
            assert [r[:2] for r in mine] == [
                ("comment", "comment"),
                ("comment", "comment"),
                ("post", "post"),
                ("chat", "dm"),
                ("chat", "chat"),
            ]
            assert mine[2][2].startswith("A title")
        finally:
            eng.dispose()
