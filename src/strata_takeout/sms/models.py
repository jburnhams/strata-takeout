"""Tables of the `sms` schema: text messages (SMS and MMS) from phone backups, in the backup's own shape. One account = one person's set of
backups. The backups overlap (each new one repeats the older messages), so a message is identified by `key` (a hash of address, second,
direction and content) and a reload replaces the account's rows; the shared cross-platform view is `unified.messages_all`.

  messages   `kind` sms/mms, `address` the other party's number (as written, spaces dropped), `box` the Android box code
             (1 inbox, 2 sent, 3 draft, 4 outbox, 5 failed), `source` the first file it was found in.
  parts      MMS content other than the layout: `ct` the content type, text in `text`, files written under the job's media folder
             (`path`, relative to it, so the same path a filecat catalogue of that folder shows).
  sources    one row per backup file loaded (size, mtime, rows) so an unchanged set is skipped.

Times are timestamptz (UTC). Portable types only (tests run on SQLite)."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, MetaData, String, Text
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
    source: Mapped[str] = mapped_column(String(255), primary_key=True)  # the backup file's name
    format: Mapped[str] = mapped_column(String(16))
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_sms_messages_at", "at"), Index("ix_sms_messages_address", "account", "address", "at"))
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    source: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(8))
    address: Mapped[str] = mapped_column(Text, default="")
    contact_name: Mapped[str | None] = mapped_column(Text, default=None)  # as the backup app resolved it at the time
    from_me: Mapped[bool] = mapped_column(Boolean, default=False)
    box: Mapped[int] = mapped_column(Integer, default=1)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    read: Mapped[bool] = mapped_column(Boolean, default=True)
    subject: Mapped[str | None] = mapped_column(Text, default=None)
    body: Mapped[str] = mapped_column(Text, default="")
    protocol: Mapped[str | None] = mapped_column(String(16), default=None)
    recipients: Mapped[str | None] = mapped_column(
        Text, default=None
    )  # MMS: JSON [[address, type], ...] (type 137 from, 151 to, 130 cc)
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)


class Part(Base):
    __tablename__ = "parts"
    account: Mapped[str] = mapped_column(String(32), primary_key=True)
    message_key: Mapped[str] = mapped_column(String(40), primary_key=True)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    ct: Mapped[str] = mapped_column(String(100))
    name: Mapped[str | None] = mapped_column(Text, default=None)
    text: Mapped[str | None] = mapped_column(Text, default=None)
    path: Mapped[str | None] = mapped_column(Text, default=None)
    size: Mapped[int | None] = mapped_column(BigInteger, default=None)
