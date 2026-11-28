"""Tables of the `iphone` schema: what an iOS backup holds besides WhatsApp, each source in its native shape (the
shared, cross-source views come on top, see `unified`). One account = one phone's backup; every table is keyed by
(account, row_id), the backup's own row id, so a reload replaces and never duplicates.

  messages       iMessage and SMS (`sms.db`): `service` iMessage/SMS/RCS, `handle` the other party's address, reactions
                 and edits are rows too (`associated_type`/`associated_guid`).
  chats, handles, attachments   the conversation, address and file rows `messages` points at; an attachment's file is
                 `backup_path` (relative path inside the backup's MediaDomain), not extracted here.
  contacts, contact_values      the address book: one row per person, one per phone/e-mail/address/URL/date/profile.
  calendars, events             calendar items; `entity_type` tells events from reminders.
  calls          call history (phone, FaceTime, third-party).

Times are timestamptz (UTC). Portable types only (tests run on SQLite)."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, MetaData, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column
from strata_python.db import NAMING_CONVENTION


class Base(MappedAsDataclass, DeclarativeBase):  # written out, not make_base(): ty cannot subclass a returned class
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str | None] = mapped_column(default=None)


class Source(Base):
    """One load of one backup: what it was (size/mtime/key) so an unchanged backup is skipped."""

    __tablename__ = "sources"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    path: Mapped[str] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Handle(Base):
    __tablename__ = "handles"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    address: Mapped[str] = mapped_column(Text)
    service: Mapped[str | None] = mapped_column(String(32), default=None)
    country: Mapped[str | None] = mapped_column(String(8), default=None)


class Chat(Base):
    __tablename__ = "chats"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guid: Mapped[str] = mapped_column(Text)
    identifier: Mapped[str | None] = mapped_column(Text, default=None)
    service: Mapped[str | None] = mapped_column(String(32), default=None)
    display_name: Mapped[str | None] = mapped_column(Text, default=None)
    is_group: Mapped[bool] = mapped_column(Boolean, default=False)
    members: Mapped[int] = mapped_column(Integer, default=0)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_iphone_messages_chat_at", "account", "chat_row", "at"),
        Index("ix_iphone_messages_at", "at"),
    )
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guid: Mapped[str] = mapped_column(Text, default="")
    chat_row: Mapped[int | None] = mapped_column(BigInteger, default=None)
    handle: Mapped[str | None] = mapped_column(
        Text, default=None
    )  # the other party's address (null: the chat itself or me)
    from_me: Mapped[bool] = mapped_column(Boolean, default=False)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    service: Mapped[str | None] = mapped_column(String(32), default=None)
    text: Mapped[str | None] = mapped_column(Text, default=None)
    subject: Mapped[str | None] = mapped_column(Text, default=None)
    kind: Mapped[str] = mapped_column(String(16), default="text")  # text / reaction / system / attachment
    has_attachments: Mapped[bool] = mapped_column(Boolean, default=False)
    associated_type: Mapped[int | None] = mapped_column(Integer, default=None)
    associated_guid: Mapped[str | None] = mapped_column(Text, default=None)
    item_type: Mapped[int | None] = mapped_column(Integer, default=None)


class Attachment(Base):
    __tablename__ = "attachments"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_row: Mapped[int | None] = mapped_column(BigInteger, default=None)
    guid: Mapped[str] = mapped_column(Text, default="")
    name: Mapped[str | None] = mapped_column(Text, default=None)
    mime: Mapped[str | None] = mapped_column(String(128), default=None)
    uti: Mapped[str | None] = mapped_column(String(128), default=None)
    size: Mapped[int | None] = mapped_column(BigInteger, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    backup_path: Mapped[str | None] = mapped_column(Text, default=None)


class Contact(Base):
    __tablename__ = "contacts"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    display_name: Mapped[str | None] = mapped_column(Text, default=None)
    first: Mapped[str | None] = mapped_column(Text, default=None)
    middle: Mapped[str | None] = mapped_column(Text, default=None)
    last: Mapped[str | None] = mapped_column(Text, default=None)
    nickname: Mapped[str | None] = mapped_column(Text, default=None)
    organization: Mapped[str | None] = mapped_column(Text, default=None)
    department: Mapped[str | None] = mapped_column(Text, default=None)
    job_title: Mapped[str | None] = mapped_column(Text, default=None)
    birthday: Mapped[str | None] = mapped_column(String(32), default=None)
    note: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ContactValue(Base):
    __tablename__ = "contact_values"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    contact_row: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))  # phone / email / address / url / date / profile / other
    property: Mapped[int | None] = mapped_column(Integer, default=None)
    label: Mapped[str | None] = mapped_column(Text, default=None)
    value: Mapped[str | None] = mapped_column(Text, default=None)


class Calendar(Base):
    __tablename__ = "calendars"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str | None] = mapped_column(Text, default=None)
    type: Mapped[str | None] = mapped_column(String(32), default=None)
    color: Mapped[str | None] = mapped_column(String(32), default=None)
    store_id: Mapped[int | None] = mapped_column(Integer, default=None)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_iphone_events_start", "start_at"),)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    calendar_row: Mapped[int | None] = mapped_column(BigInteger, default=None)
    summary: Mapped[str | None] = mapped_column(Text, default=None)
    description: Mapped[str | None] = mapped_column(Text, default=None)
    location: Mapped[str | None] = mapped_column(Text, default=None)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    timezone: Mapped[str | None] = mapped_column(String(64), default=None)
    url: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[int | None] = mapped_column(Integer, default=None)
    entity_type: Mapped[int | None] = mapped_column(Integer, default=None)  # 2 event, 3 reminder
    has_recurrences: Mapped[bool] = mapped_column(Boolean, default=False)
    uid: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Call(Base):
    __tablename__ = "calls"
    __table_args__ = (Index("ix_iphone_calls_at", "at"),)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    row_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    seconds: Mapped[float | None] = mapped_column(Float, default=None)
    address: Mapped[str | None] = mapped_column(Text, default=None)
    name: Mapped[str | None] = mapped_column(Text, default=None)
    outgoing: Mapped[bool] = mapped_column(Boolean, default=False)
    answered: Mapped[bool] = mapped_column(Boolean, default=False)
    call_type: Mapped[int | None] = mapped_column(Integer, default=None)
    service_provider: Mapped[str | None] = mapped_column(String(128), default=None)
    country: Mapped[str | None] = mapped_column(String(8), default=None)
    unique_id: Mapped[str | None] = mapped_column(String(64), default=None)
