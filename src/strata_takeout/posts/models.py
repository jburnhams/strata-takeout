"""Tables of the `posts` schema: short public writing that some exports hold beside a lot else (Google Maps reviews from
Takeout, Strava activity descriptions, Amazon product reviews), one row each in the export's own terms. One account = one
person; each `source` (`maps-review`, `strava-activity`, `amazon-review`; see `parse.READERS`) of an account is loaded on its own, and a
changed file replaces that source's rows. The table is `messages` like every other platform schema, so the unified views
find it the same way (`unified.messages_all`, `unified.my_writing`).

  messages   `ext_id` the export's id (the place's link, the activity id, the product id), `at` when it was written,
             `about` what it is about (a place, a product, an activity type), `title` (an activity's own name, a
             review's title), `body` the text, `note` a private note (Strava), `rating` stars, `url`, `raw` the
             complete exported record as JSON.
  sources    each loaded file's size and mtime, so an unchanged one is skipped.

Times are timestamptz (UTC). Portable types only (tests run on SQLite)."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, MetaData, String, Text, UniqueConstraint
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
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    path: Mapped[str] = mapped_column(Text)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("account", "source", "ext_id"), Index("ix_posts_messages_at", "at"))
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str] = mapped_column(String(200))
    at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    about: Mapped[str | None] = mapped_column(Text, default=None)
    title: Mapped[str | None] = mapped_column(Text, default=None)
    body: Mapped[str | None] = mapped_column(Text, default=None)
    note: Mapped[str | None] = mapped_column(Text, default=None)
    rating: Mapped[int | None] = mapped_column(Integer, default=None)
    url: Mapped[str | None] = mapped_column(Text, default=None)
    raw: Mapped[str | None] = mapped_column(Text, default=None)
