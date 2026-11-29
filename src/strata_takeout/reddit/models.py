"""Tables of the `reddit` schema: a Reddit data export (the CSV files of the zip), in the export's own shape. One account = one export owner.
A reload replaces the account's rows; the cross-platform views are in `unified`.

  accounts      an account id the job chose; `username` is the Reddit name the export states (`statistics.csv`), used to tell the owner's own lines.
  sources       the CSV files read, with size and mtime, so an unchanged export is skipped.
  messages      everything someone wrote. `kind` is comment | post | dm | chat. `audience` is `subreddit` (comments, posts: `conversation_name` = the
                subreddit) or `private` (dm, chat). `conversation_id` is the post a comment belongs to, the message thread, or the chat room.
                `parent_ext_id` is what a comment answers (a comment id, empty for a top-level one). `by_owner` marks the owner's own lines.
                `raw` keeps the complete exported row as JSON, minus the `ip` column, which is never stored.
  votes         the owner's up/down votes (kind comment | post | poll): `ref` the exported id (a poll vote's post id), `permalink` as exported (cut short
                in the export), `direction` up | down, `raw` the rest (polls: selection, stake).
  collections   the owner's lists: kind saved_post | saved_comment | hidden_post | subscribed_subreddit, `ref`, `permalink`, `subreddit`.

Times are timestamptz (UTC). Portable types only (tests run on SQLite)."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column
from strata_python.db import NAMING_CONVENTION


class Base(MappedAsDataclass, DeclarativeBase):  # written out, not make_base(): ty cannot subclass a returned class
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str | None] = mapped_column(default=None)
    username: Mapped[str | None] = mapped_column(String(64), default=None)


class Source(Base):
    __tablename__ = "sources"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(255), primary_key=True)  # the file, relative to the export folder
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("account", "kind", "ext_id"),
        Index("ix_reddit_messages_at", "account", "at"),
        Index("ix_reddit_messages_conversation", "account", "conversation_id", "at"),
        Index("ix_reddit_messages_subreddit", "account", "subreddit"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(16))
    ext_id: Mapped[str] = mapped_column(String(255))
    audience: Mapped[str] = mapped_column(String(16))
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    by_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    author: Mapped[str | None] = mapped_column(Text, default=None)
    recipient: Mapped[str | None] = mapped_column(Text, default=None)
    subreddit: Mapped[str | None] = mapped_column(Text, default=None)
    conversation_id: Mapped[str | None] = mapped_column(Text, default=None)
    conversation_name: Mapped[str | None] = mapped_column(Text, default=None)
    title: Mapped[str | None] = mapped_column(Text, default=None)
    body: Mapped[str | None] = mapped_column(Text, default=None)
    url: Mapped[str | None] = mapped_column(Text, default=None)
    permalink: Mapped[str | None] = mapped_column(Text, default=None)
    parent_ext_id: Mapped[str | None] = mapped_column(String(255), default=None)
    raw: Mapped[str | None] = mapped_column(Text, default=None)


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (Index("ix_reddit_votes_ref", "account", "kind", "ref"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(16))
    ref: Mapped[str] = mapped_column(String(255))
    direction: Mapped[str | None] = mapped_column(String(16), default=None)
    permalink: Mapped[str | None] = mapped_column(Text, default=None)
    raw: Mapped[str | None] = mapped_column(Text, default=None)


class Collection(Base):
    __tablename__ = "collections"
    __table_args__ = (Index("ix_reddit_collections_kind", "account", "kind"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(24))
    ref: Mapped[str | None] = mapped_column(String(255), default=None)
    permalink: Mapped[str | None] = mapped_column(Text, default=None)
    subreddit: Mapped[str | None] = mapped_column(Text, default=None)
