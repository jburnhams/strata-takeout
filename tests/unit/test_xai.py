"""xAI (Grok) export loader: a synthetic export folder (no real data) into the `xai` schema, and its parts of the unified views."""

import json
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.unified import view
from strata_takeout.xai import ingest, parse
from strata_takeout.xai.models import Asset, Conversation, MediaPost, Message

pytestmark = pytest.mark.db_app("xai")


def ms(n):
    return {"$date": {"$numberLong": str(n)}}


@pytest.fixture
def export(tmp_path):
    d = tmp_path / "export" / "ttl" / "30d" / "export_data" / "u1"  # nested, as the archive is
    (d / "prod-mc-asset-server" / "a1").mkdir(parents=True)
    (d / "prod-mc-asset-server" / "a1" / "content").write_bytes(b"12345")
    (d / "prod-mc-auth-mgmt-api.json").write_text(
        '{"user": {"email": "secret@example.com"}, "sessions": [{"ip": "203.0.113.9"}]}'
    )
    (d / "prod-mc-billing.json").write_text("{}")
    resp = lambda i, sender, msg, t, parent=None, **kw: {"response": {"_id": i, "conversation_id": "c1", "message": msg, "sender": sender,
                                                                      "create_time": ms(t), "parent_response_id": parent, "model": "m", **kw}}  # fmt: skip
    data = {
        "conversations": [
            {"conversation": {"id": "c1", "title": "Plan", "summary": "s", "create_time": "2025-01-01T10:00:00Z",
                              "modify_time": "2025-01-01T11:00:00Z", "starred": True, "creation_source": "app"},
             "responses": [resp("r1", "human", "my question", 1735725600000, file_attachments=["a1"]),
                           resp("r2", "ASSISTANT", "an answer", 1735725605000, "r1", thinking_trace="hm"),
                           resp("r2", "assistant", "repeat", 1735725605000)]},
            {"conversation": {"id": "c2", "title": None}, "responses": [resp("r3", "human", "second", 1735725700000)]},
            {"conversation": {}, "responses": []},
        ],
        "media_posts": [{"id": "p1", "original_prompt": "a cat", "media_type": "image", "create_time": "2025-02-01T10:00:00.5Z", "link": "https://x/p1"}],
    }  # fmt: skip
    (d / "prod-grok-backend.json").write_text(json.dumps(data))
    return d.parents[3]


def test_readers(export):
    [(c1, m1), (c2, m2)] = list(parse.conversations(export))
    assert c1["name"] == "Plan" and c1["starred"] and c1["created_at"].year == 2025 and c2["name"] is None
    assert [(m["role"], m["by_owner"], m["text"], m["n_files"]) for m in m1] == [
        ("human", True, "my question", 1),
        ("assistant", False, "an answer", 0),
    ]
    assert m1[0]["at"].isoformat() == "2025-01-01T10:00:00+00:00" and m1[1]["parent_ext_id"] == "r1" and len(m2) == 1  # fmt: skip
    assert [a["ext_id"] for a in parse.assets(export)] == ["a1"]
    assert [p["prompt"] for p in parse.media_posts(export)] == ["a cat"]
    assert (
        parse.when("bad") is None
        and parse.when(None) is None
        and parse.when(True) is None
        and parse.when(ms(0)) is None
        and parse.when({"$date": 5000}).second == 5
    )
    assert "prod-mc-auth-mgmt-api.json" not in {p.name for p in parse.files(export)}  # never read


def test_newest_export_wins(export):
    old = export / "ttl" / "30d" / "export_data" / "u0"
    old.mkdir(parents=True)
    (old / "prod-grok-backend.json").write_text('{"conversations": []}')
    os.utime(old / "prod-grok-backend.json", ns=(1, 1))
    assert parse.backend(export).parent.name == "u1"
    os.utime(parse.backend(export), ns=(0, 0))
    assert parse.backend(export).parent.name == "u0"


def test_sync_is_idempotent(db_session, export):
    res = ingest.sync(db_session, "acct", str(export), label="Main")
    assert res == {"conversations": 2, "human": 2, "assistant": 1, "media_posts": 1, "assets": 1}
    assert db_session.scalar(select(func.count()).select_from(Message)) == 3  # the repeated response once
    assert db_session.scalar(select(func.count()).select_from(Asset)) == 1
    assert db_session.scalar(select(func.count()).select_from(MediaPost)) == 1
    assert ingest.sync(db_session, "acct", str(export)) is None
    assert ingest.sync(db_session, "acct", str(export), force=True) is not None
    assert db_session.scalar(select(func.count()).select_from(Conversation)) == 2  # replaced, not doubled
    backend = parse.backend(export)
    backend.write_text(backend.read_text().replace("second", "second!"))
    os.utime(backend, ns=(1, 2))
    assert ingest.sync(db_session, "acct", str(export)) is not None
    assert ingest.sync(db_session, "acct", str(export / "missing")) == {}


def test_unified_parts(export):
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("xai", "unified"):
                Project.load(view.__file__ if app == "unified" else ingest.__file__, app).upgrade(eng)
            xa = create_engine(url, connect_args={"options": "-csearch_path=xai"})
            try:
                with Session(xa) as s, s.begin():
                    ingest.sync(s, "acct", str(export))
            finally:
                xa.dispose()
            with eng.begin() as c:
                assert view.build(c) == ["xai"]
                assert view.build_my_writing(c) == ["xai"]
            with eng.connect() as c:
                n = c.execute(
                    text("SELECT count(*), count(*) FILTER (WHERE sender = 'me') FROM unified.messages_all")
                ).one()
                mine = c.execute(text("SELECT source, kind, detail, text FROM unified.my_writing ORDER BY at")).all()
            assert tuple(n) == (3, 2)
            assert [tuple(r) for r in mine] == [
                ("app", "prompt", "human", "my question"),
                ("grok", "prompt", "human", "second"),
            ]
        finally:
            eng.dispose()
