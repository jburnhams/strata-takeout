"""Tables of the `claude` schema: the conversations of a claude.ai data export, in the export's own shape. One account = one export
owner. Three sources inside one export: `chat` (claude.ai chats, `conversations.json`), `design` (`design_chats/*.json`) and `channel`
(Claude Code project threads, `claude_code_cloud/channels/`). A reload replaces the account's rows; the cross-platform views are in `unified`.

  conversations  one chat, design chat or project channel: `ext_id` the export's uuid, `name`, `info` the rest of the record as JSON.
  messages       one turn: `role` human | assistant | agent | notice (an automatic line in a channel), `by_owner` when the export's owner
                 wrote it (the account uuid of `users.json`), `text` as exported, `parent_ext_id` the turn it follows or answers,
                 `raw` the complete exported record as JSON.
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
    __table_args__ = (UniqueConstraint("account", "kind", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(16))  # chat | design | channel
    ext_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    info: Mapped[str | None] = mapped_column(Text, default=None)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("account", "kind", "ext_id"),
        Index("ix_claude_messages_at", "at"),
        Index("ix_claude_messages_conversation", "conversation_id", "at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(16))  # the conversation's kind
    ext_id: Mapped[str] = mapped_column(String(64))
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id"))
    role: Mapped[str] = mapped_column(String(16))
    by_owner: Mapped[bool] = mapped_column(Boolean, default=False)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    text: Mapped[str | None] = mapped_column(Text, default=None)
    parent_ext_id: Mapped[str | None] = mapped_column(String(64), default=None)
    n_files: Mapped[int] = mapped_column(Integer, default=0)
    raw: Mapped[str | None] = mapped_column(Text, default=None)
