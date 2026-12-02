"""Tables of the `xai` schema: the Grok conversations of an xAI data export, in the export's own shape. One account = one export owner.
A reload replaces the account's rows; the cross-platform views are in `unified`.

  conversations  one Grok conversation: `ext_id` the export's id, `name` (title), `summary`, `source` (where it was started), `info`
                 the exported conversation record as JSON.
  messages       one response: `role` human | assistant, `by_owner` for the human side, `text` as exported, `parent_ext_id` the response
                 it follows, `model`, `n_files` attachments and generated images, `raw` the complete record (thinking traces, search
                 results and cited posts included) as JSON.
  media_posts    Grok Imagine posts: the prompt, kind (image | video) and the link.
  assets         the asset files of the export (id and size; the bytes stay in the extracted tree).
  sources        the export files' fingerprints (size, mtime) so an unchanged export is skipped.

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


class Source(Base):
    __tablename__ = "sources"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(255), primary_key=True)  # the export file, relative to the export folder
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (UniqueConstraint("account", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    ext_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str | None] = mapped_column(Text, default=None)
    summary: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    starred: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str | None] = mapped_column(String(32), default=None)
    info: Mapped[str | None] = mapped_column(Text, default=None)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("account", "ext_id"),
        Index("ix_xai_messages_at", "at"),
        Index("ix_xai_messages_conversation", "conversation_id", "at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    ext_id: Mapped[str] = mapped_column(String(64))
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))
    by_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    text: Mapped[str | None] = mapped_column(Text, default=None)
    parent_ext_id: Mapped[str | None] = mapped_column(String(64), default=None)
    model: Mapped[str | None] = mapped_column(String(64), default=None)
    n_files: Mapped[int] = mapped_column(Integer, default=0)
    raw: Mapped[str | None] = mapped_column(Text, default=None)


class MediaPost(Base):
    __tablename__ = "media_posts"
    __table_args__ = (UniqueConstraint("account", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    ext_id: Mapped[str] = mapped_column(String(64))
    media_type: Mapped[str | None] = mapped_column(String(16), default=None)
    prompt: Mapped[str | None] = mapped_column(Text, default=None)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    link: Mapped[str | None] = mapped_column(Text, default=None)


class Asset(Base):
    __tablename__ = "assets"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    ext_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
