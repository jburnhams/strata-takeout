"""Tables of the `pim` schema: contacts and calendar items from any source in ONE shape (Outlook PSTs, Google Takeout vCard/iCalendar files, ...), each keeping ALL of its data:
typed columns for the common fields plus `raw` (the source's own text, so nothing is lost and a re-parse stays possible). Phone backups keep their native tables (`iphone`); `unified`
puts both under one view. People are NOT merged here: two sources that know the same person are two rows (a view or a later step may link them).

  accounts, sources   an account id the job chose, and what each (account, source) was last loaded from (size/mtime), so `sync` skips an unchanged input.
                      `source` is `pst` (Outlook data file), `vcard` (a vCard file or folder, e.g. a Google Takeout `Contacts/`), `ical` (a folder of .ics calendars).
  contacts            one row per person/organisation: display name and name parts, organisation, title, birthday, note, categories (group labels), created/modified.
                      `raw` = {"vcard": the card's text}.
  contact_values      the repeating parts: `kind` phone | email | address | url | date | profile | other, a `label` (home, work, mobile, ...) and the `value`.
  calendars           a calendar: Google exports one .ics per calendar (name from X-WR-CALNAME, else the file name).
  events              one row per VEVENT: summary, description, location, start/end (UTC; `all_day` for date-only items, `tz` the zone it was written in), status, transparency,
                      rrule, exdates, organiser, `recurrence_id` for an edited instance of a recurring event, sequence, created/modified, categories. `raw` = {"ics": the event's text}
                      (alarms, conference links and every vendor property stay in it).
  event_attendees     name, address, role and response of each ATTENDEE.

Times are timestamptz (UTC). Portable types only (tests run on SQLite); `raw` is JSON (JSONB on Postgres)."""

from datetime import datetime

from sqlalchemy import (
    JSON,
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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column
from strata_python.db import NAMING_CONVENTION


class Base(MappedAsDataclass, DeclarativeBase):  # written out, not make_base(): ty cannot subclass a returned class
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


Json = JSON().with_variant(JSONB(), "postgresql")


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str | None] = mapped_column(default=None)


class Source(Base):
    __tablename__ = "sources"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    path: Mapped[str] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Contact(Base):
    __tablename__ = "contacts"
    __table_args__ = (Index("ix_pim_contacts_name", "display_name"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str | None] = mapped_column(Text, default=None)  # the source's own id (vCard UID), when it has one
    display_name: Mapped[str | None] = mapped_column(Text, default=None)
    first: Mapped[str | None] = mapped_column(Text, default=None)
    middle: Mapped[str | None] = mapped_column(Text, default=None)
    last: Mapped[str | None] = mapped_column(Text, default=None)
    prefix: Mapped[str | None] = mapped_column(Text, default=None)
    suffix: Mapped[str | None] = mapped_column(Text, default=None)
    nickname: Mapped[str | None] = mapped_column(Text, default=None)
    organization: Mapped[str | None] = mapped_column(Text, default=None)
    job_title: Mapped[str | None] = mapped_column(Text, default=None)
    birthday: Mapped[str | None] = mapped_column(
        String(32), default=None
    )  # as written: 1980-02-03, --0203 (no year), ...
    note: Mapped[str | None] = mapped_column(Text, default=None)
    categories: Mapped[str | None] = mapped_column(Text, default=None)  # group labels, comma-separated
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    raw: Mapped[dict | None] = mapped_column(Json, default=None)


class ContactValue(Base):
    __tablename__ = "contact_values"
    __table_args__ = (
        Index("ix_pim_contact_values_contact", "contact_id"),
        Index("ix_pim_contact_values_value", "kind", "value"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    contact_id: Mapped[int] = mapped_column(ForeignKey("contacts.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # phone | email | address | url | date | profile | other
    value: Mapped[str | None] = mapped_column(Text, default=None)
    label: Mapped[str | None] = mapped_column(Text, default=None)


class Calendar(Base):
    __tablename__ = "calendars"
    __table_args__ = (UniqueConstraint("account", "source", "ext_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str] = mapped_column(Text)  # file name or folder path inside the source
    name: Mapped[str | None] = mapped_column(Text, default=None)
    timezone: Mapped[str | None] = mapped_column(String(64), default=None)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (Index("ix_pim_events_start", "start_at"), Index("ix_pim_events_uid", "uid"))
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    calendar_id: Mapped[int | None] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), default=None)
    uid: Mapped[str | None] = mapped_column(Text, default=None)
    recurrence_id: Mapped[str | None] = mapped_column(
        Text, default=None
    )  # set on an edited instance of a recurring event
    summary: Mapped[str | None] = mapped_column(Text, default=None)
    description: Mapped[str | None] = mapped_column(Text, default=None)
    location: Mapped[str | None] = mapped_column(Text, default=None)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False)
    tz: Mapped[str | None] = mapped_column(String(64), default=None)
    status: Mapped[str | None] = mapped_column(String(32), default=None)
    transparency: Mapped[str | None] = mapped_column(String(32), default=None)
    rrule: Mapped[str | None] = mapped_column(Text, default=None)
    exdates: Mapped[str | None] = mapped_column(Text, default=None)
    organizer: Mapped[str | None] = mapped_column(Text, default=None)
    categories: Mapped[str | None] = mapped_column(Text, default=None)
    sequence: Mapped[int | None] = mapped_column(Integer, default=None)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    raw: Mapped[dict | None] = mapped_column(Json, default=None)


class Attendee(Base):
    __tablename__ = "event_attendees"
    __table_args__ = (Index("ix_pim_attendees_event", "event_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    address: Mapped[str | None] = mapped_column(Text, default=None)
    name: Mapped[str | None] = mapped_column(Text, default=None)
    role: Mapped[str | None] = mapped_column(String(32), default=None)
    response: Mapped[str | None] = mapped_column(String(32), default=None)
