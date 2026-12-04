"""OpenAI (ChatGPT) export loader: a synthetic export folder (no real data) into the `openai` schema, and its parts of the unified views."""

import json
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.openai import ingest, parse
from strata_takeout.openai.models import Conversation, Message, Task, Turn
from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("openai")


def node(nid, parent, role, ctype, parts, t=1735725600.5, **meta):
    msg = None if role is None else {"id": nid, "author": {"role": role}, "create_time": t,
                                     "content": {"content_type": ctype, "parts": parts}, "metadata": meta}  # fmt: skip
    return nid, {"id": nid, "message": msg, "parent": parent, "children": []}


@pytest.fixture
def export(tmp_path):
    d = tmp_path / "export"
    (d / "sub").mkdir(parents=True)
    (d / "user.json").write_text('{"email": "someone@example.com"}')  # never read
    mapping = dict([
        node("root", None, None, None, []),
        node("m1", "root", "user", "text", ["my question"]),
        node("m2", "m1", "assistant", "thoughts", [], model_slug="m"),
        node("m3", "m2", "assistant", "text", ["an answer"], model_slug="m"),
        node("m4", "m1", "assistant", "text", ["another branch"], model_slug="m"),
        node("m5", "m3", "user", "multimodal_text", ["look", {"asset_pointer": "x"}]),
        node("m6", "m5", "system", "text", ["hidden"]),
    ])  # fmt: skip
    chats = [
        {
            "id": "c1",
            "title": "Plan",
            "create_time": 1735725600.0,
            "update_time": 1735725700.0,
            "is_archived": False,
            "is_starred": True,
            "default_model_slug": "gpt",
            "mapping": mapping,
        },
        {"id": "c2", "title": None, "create_time": 0, "mapping": {"x": {"message": None}}},
        {"title": "no id"},
    ]
    (d / "sub" / "conversations-000.json").write_text(json.dumps(chats))
    codex = [{"id": "t1", "title": "Port", "archived": True, "turns": [
        {"id": "t1u", "role": "user", "input_items": [{"type": "message", "role": "user", "content": [{"content_type": "text", "text": "do it"}]}]},
        {"id": "t1a", "role": "assistant", "input_items": []},
    ]}]  # fmt: skip
    (d / "codex-000.json").write_text(json.dumps(codex))
    return d


def test_readers(export):
    [(c1, m1), (c2, m2)] = list(parse.conversations(export))
    assert c1["title"] == "Plan" and c1["starred"] and c1["created_at"].year == 2025 and c2["title"] is None
    by = {m["ext_id"]: m for m in m1}
    assert by["m1"]["by_owner"] and by["m1"]["text"] == "my question"
    assert by["m2"]["text"] is None and by["m2"]["role"] == "assistant"  # thoughts stay in raw
    assert by["m5"]["n_files"] == 1 and by["m5"]["text"] == "look" and by["m4"]["parent_ext_id"] == "m1"
    assert "mapping" not in json.loads(c1["info"])
    [(t, turns)] = list(parse.tasks(export))
    assert t["title"] == "Port" and t["archived"] and [x["text"] for x in turns] == ["do it", None]
    assert len(parse.files(export)) == 2 and "someone" not in " ".join(str(p) for p in parse.files(export))


def test_sync_idempotent(db_session, export):
    Project.load(ingest.__file__, "openai").upgrade(db_session.get_bind())
    assert ingest.sync(db_session, "acct", str(export / "missing")) == {}
    assert ingest.sync(db_session, "acct", str(export), label="L") == {
        "conversations": 2,
        "user": 2,
        "assistant": 3,
        "other": 1,
        "tasks": 1,
        "turns": 2,
    }
    db_session.commit()
    assert ingest.sync(db_session, "acct", str(export)) is None
    assert db_session.scalar(select(func.count()).select_from(Message)) == 6
    assert db_session.scalar(select(func.count()).select_from(Conversation)) == 2
    assert db_session.scalar(select(func.count()).select_from(Task)) == 1
    assert db_session.scalar(select(func.count()).select_from(Turn)) == 2
    f = next(p for p in parse.files(export) if p.name.startswith("conversations"))
    f.write_text(f.read_text().replace("Plan", "Plan!"))
    os.utime(f, ns=(1, 2))
    assert ingest.sync(db_session, "acct", str(export)) is not None
    db_session.commit()
    assert db_session.scalar(select(Conversation.title).where(Conversation.ext_id == "c1")) == "Plan!"
    assert db_session.scalar(select(func.count()).select_from(Message)) == 6


def test_unified_parts(export):
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("openai", "unified"):
                Project.load(view.__file__ if app == "unified" else ingest.__file__, app).upgrade(eng)
            oa = create_engine(url, connect_args={"options": "-csearch_path=openai"})
            try:
                with Session(oa) as s, s.begin():
                    ingest.sync(s, "acct", str(export))
            finally:
                oa.dispose()
            with eng.begin() as c:
                assert view.build(c) == ["openai"]
                assert view.build_my_writing(c) == ["openai"]
            with eng.connect() as c:
                n = c.execute(
                    text("SELECT count(*), count(*) FILTER (WHERE sender = 'me') FROM unified.messages_all")
                ).one()
                mine = c.execute(
                    text("SELECT source, kind, detail, text FROM unified.my_writing ORDER BY at, text")
                ).all()
            assert tuple(n) == (4, 2)
            assert [tuple(r) for r in mine] == [
                ("chatgpt", "prompt", "user", "look"),
                ("chatgpt", "prompt", "user", "my question"),
            ]
        finally:
            eng.dispose()
