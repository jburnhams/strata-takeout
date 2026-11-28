"""claude.ai export loader: a synthetic export folder (no real data) into the `claude` schema, and its parts of the unified views."""

import json
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.claude import ingest, parse
from strata_takeout.claude.models import Conversation, Message
from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("claude")

ME, OTHER = "u-me", "u-other"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def export(tmp_path):
    d = tmp_path / "export"
    write(d / "users.json", [{"uuid": ME, "full_name": "x"}])
    write(
        d / "conversations.json",
        [
            {
                "uuid": "c1", "name": "Plan", "created_at": "2025-01-01T10:00:00Z", "updated_at": "2025-01-01T11:00:00Z", "account": {"uuid": ME},
                "chat_messages": [
                    {"uuid": "m1", "text": "my question", "content": [], "sender": "human", "created_at": "2025-01-01T10:00:00Z",
                     "parent_message_uuid": "00000000", "files": [{"file_name": "a.txt"}], "attachments": []},
                    {"uuid": "m2", "text": "", "content": [{"type": "text", "text": "an"}, {"type": "tool_use"}, {"type": "text", "text": "answer"}],
                     "sender": "assistant", "created_at": "2025-01-01T10:00:05Z", "parent_message_uuid": "m1"},
                    {"uuid": "m2", "text": "repeat", "sender": "assistant", "created_at": "2025-01-01T10:00:05Z"},
                ],
            }
        ],
    )  # fmt: skip
    write(
        d / "design_chats" / "d1.json",
        {"uuid": "d1", "title": "Logo", "created_at": "2025-02-01T10:00:00Z", "messages": [
            {"uuid": "x1", "role": "user", "content": {"authorAccountUuid": ME, "content": "make it blue"}, "created_at": "2025-02-01T10:00:00Z"},
            {"uuid": "x2", "role": "assistant", "content": {"content": [{"type": "text", "text": "done"}]}, "created_at": "2025-02-01T10:01:00Z"},
        ]},
    )  # fmt: skip
    ch = d / "claude_code_cloud" / "channels"
    write(
        ch / "channels.json",
        {
            "claude_code_cloud": [
                {"channel_id": "ch1", "content": {"name": "Proj"}, "created_at": "2025-03-01T10:00:00Z"}
            ]
        },
    )
    write(
        ch / "messages.json",
        {"claude_code_cloud": [
            {"message_id": "k1", "channel_id": "ch1", "author_account_uuid": ME, "text": "do the thing", "created_at": "2025-03-01T10:00:00Z",
             "thread_root_message_id": "k1", "in_reply_to_message_id": None, "attachments": []},
            {"message_id": "k2", "channel_id": "ch1", "author_account_uuid": None, "author_agent_id": "a", "text": "on it",
             "created_at": "2025-03-01T10:01:00Z", "thread_root_message_id": "k1", "in_reply_to_message_id": "k1"},
            {"message_id": "k3", "channel_id": "ch1", "author_account_uuid": None, "text": None, "notice": {"text": "joined"},
             "created_at": "2025-03-01T10:02:00Z", "thread_root_message_id": "k1"},
            {"message_id": "k4", "channel_id": "ch1", "author_account_uuid": OTHER, "text": "not mine", "created_at": "2025-03-01T10:03:00Z"},
        ]},
    )  # fmt: skip
    (d / "notes.txt").write_text("ignored")
    return d


def test_readers(export):
    me = parse.owner(export)
    assert me == ME
    [(conv, msgs)] = list(parse.chats(export, me))
    assert conv["name"] == "Plan" and [m["by_owner"] for m in msgs] == [True, False, False]
    assert msgs[1]["text"] == "an\n\nanswer" and msgs[0]["n_files"] == 1  # text blocks joined, tool blocks dropped
    [(_, d)] = list(parse.designs(export, me))
    assert [(m["role"], m["by_owner"], m["text"]) for m in d] == [
        ("human", True, "make it blue"),
        ("assistant", False, "done"),
    ]
    [(_, c)] = list(parse.channels(export, me))
    assert [(m["role"], m["by_owner"], m["text"]) for m in c] == [
        ("human", True, "do the thing"), ("agent", False, "on it"), ("notice", False, "joined"), ("human", False, "not mine"),
    ]  # fmt: skip
    assert parse.when("bad") is None and parse.blocks_text(None) is None


def test_sync_is_idempotent(db_session, export):
    res = ingest.sync(db_session, "acct", str(export), label="Main")
    assert res == {"chat": 1, "chat:human": 1, "chat:assistant": 1, "design": 1, "design:human": 1, "design:assistant": 1,
                   "channel": 1, "channel:human": 2, "channel:agent": 1, "channel:notice": 1}  # fmt: skip
    assert db_session.scalar(select(func.count()).select_from(Message)) == 8  # the repeated chat turn once
    assert ingest.sync(db_session, "acct", str(export)) is None
    assert ingest.sync(db_session, "acct", str(export), force=True) is not None
    assert db_session.scalar(select(func.count()).select_from(Conversation)) == 3  # replaced, not doubled
    write(export / "design_chats" / "d2.json", {"uuid": "d2", "messages": []})
    os.utime(export / "design_chats" / "d2.json")
    assert ingest.sync(db_session, "acct", str(export))["design"] == 2
    assert ingest.sync(db_session, "acct", str(export / "missing")) == {}


def test_unified_parts(export):
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("claude", "unified"):
                Project.load(view.__file__ if app == "unified" else ingest.__file__, app).upgrade(eng)
            from sqlalchemy.orm import Session

            cl = create_engine(url, connect_args={"options": "-csearch_path=claude"})
            try:
                with Session(cl) as s, s.begin():
                    ingest.sync(s, "acct", str(export))
            finally:
                cl.dispose()
            with eng.begin() as c:
                assert view.build(c) == ["claude"]
                assert view.build_my_writing(c) == ["claude"]
            with eng.connect() as c:
                n = c.execute(
                    text("SELECT count(*), count(*) FILTER (WHERE sender = 'me') FROM unified.messages_all")
                ).one()
                mine = c.execute(text("SELECT source, kind, detail, text FROM unified.my_writing ORDER BY at")).all()
            assert tuple(n) == (8, 3)
            assert [tuple(r) for r in mine] == [
                ("chat", "prompt", "human", "my question"),
                ("design", "prompt", "human", "make it blue"),
                ("channel", "prompt", "human", "do the thing"),
            ]
        finally:
            eng.dispose()
