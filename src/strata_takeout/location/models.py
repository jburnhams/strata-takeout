"""Tables of the `location` schema: where the owner was, from whatever exports say so. One account = one person.

  sources  one row per loaded input (a Strava folder, a Garmin activity file, ...) with its size and mtime, so an
           unchanged one is skipped and a changed one replaces its own rows.
  tracks   one row per recording (an activity): sport, times, bounding box and every fix in `data` (see `codec`).
           `duplicate_of` names the recording of the same activity that is kept instead.
  visits   stays at places, and `trips` the journeys between them (Semantic Location History).
           `used` picks one account of each stay or journey where two sources tell it.
  points   every position any source has, with `details` (where it came from) and `doubt` (why it may not be the
           owner's whereabouts: a shared album, a saved place, ...), so nothing is lost and filtering is a query.
           the queryable stream: tracks thinned to one fix per `parse.THIN_SECONDS`, plus positions that are not
           tracks (photos, activity log entries). `used` marks the points of the merged timeline (see `merge`):
           `SELECT ... FROM location.points WHERE used ORDER BY at` is "where was I".

Times are timestamptz (UTC), positions WGS84 degrees. Portable types only (tests run on SQLite)."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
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


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str | None] = mapped_column(default=None)


class Source(Base):
    __tablename__ = "sources"
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    key: Mapped[str] = mapped_column(String(300), primary_key=True)
    size: Mapped[int] = mapped_column(BigInteger)
    mtime_ns: Mapped[int] = mapped_column(BigInteger)
    rows: Mapped[int] = mapped_column(Integer)
    loaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Track(Base):
    __tablename__ = "tracks"
    __table_args__ = (UniqueConstraint("account", "source", "ext_id"), Index("ix_location_tracks_start", "start_at"))
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str] = mapped_column(String(300))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fixes: Mapped[int] = mapped_column(Integer)
    min_lat: Mapped[float] = mapped_column(Float)
    min_lon: Mapped[float] = mapped_column(Float)
    max_lat: Mapped[float] = mapped_column(Float)
    max_lon: Mapped[float] = mapped_column(Float)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    sport: Mapped[str | None] = mapped_column(String(64), default=None)
    duplicate_of: Mapped[int | None] = mapped_column(Integer, default=None)


class Point(Base):
    __tablename__ = "points"
    __table_args__ = (
        Index("ix_location_points_at", "account", "at"),
        Index("ix_location_points_src", "account", "source", "ext_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    ext_id: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    ele: Mapped[float | None] = mapped_column(Float, default=None)
    accuracy_m: Mapped[float | None] = mapped_column(Float, default=None)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    doubt: Mapped[str | None] = mapped_column(String(32), default=None)
    details: Mapped[dict | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=None)


class Visit(Base):
    """A stay at a place, as Google's Semantic Location History worked it out."""

    __tablename__ = "visits"
    __table_args__ = (
        UniqueConstraint("account", "source", "start_at"),
        Index("ix_location_visits_place", "account", "place_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    name: Mapped[str | None] = mapped_column(Text, default=None)
    address: Mapped[str | None] = mapped_column(Text, default=None)
    place_id: Mapped[str | None] = mapped_column(String(200), default=None)
    kind: Mapped[str | None] = mapped_column(String(64), default=None)  # home, work, ... when Google said
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class Stay(Base):
    """Time spent in one place, worked out from the points (see `journeys`); named when a visit says what it is."""

    __tablename__ = "stays"
    __table_args__ = (Index("ix_location_stays_start", "account", "start_at"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    name: Mapped[str | None] = mapped_column(Text, default=None)
    place_id: Mapped[str | None] = mapped_column(String(200), default=None)
    label: Mapped[str | None] = mapped_column(String(64), default=None)  # home, work, ... when Google said


class Journey(Base):
    """One movement from place to place, or a gap: the place changed and nothing recorded how (see `journeys`)."""

    __tablename__ = "journeys"
    __table_args__ = (Index("ix_location_journeys_start", "account", "start_at"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    kind: Mapped[str] = mapped_column(String(8))  # journey or gap
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    start_lat: Mapped[float] = mapped_column(Float)
    start_lon: Mapped[float] = mapped_column(Float)
    end_lat: Mapped[float] = mapped_column(Float)
    end_lon: Mapped[float] = mapped_column(Float)
    distance_m: Mapped[float] = mapped_column(Float)  # along the points; straight for a gap
    fixes: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(String(64))
    mode_from: Mapped[str] = mapped_column(String(8))  # activity, google or speed
    sources: Mapped[list] = mapped_column(JSON().with_variant(JSONB(), "postgresql"))
    track_id: Mapped[int | None] = mapped_column(Integer, default=None)
    legs: Mapped[list | None] = mapped_column(JSON().with_variant(JSONB(), "postgresql"), default=None)


class Trip(Base):
    """A journey between places, with the way of travelling Google guessed."""

    __tablename__ = "trips"
    __table_args__ = (UniqueConstraint("account", "source", "start_at"),)
    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    account: Mapped[str] = mapped_column(ForeignKey("accounts.id"))
    source: Mapped[str] = mapped_column(String(32))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    start_lat: Mapped[float] = mapped_column(Float)
    start_lon: Mapped[float] = mapped_column(Float)
    end_lat: Mapped[float] = mapped_column(Float)
    end_lon: Mapped[float] = mapped_column(Float)
    mode: Mapped[str | None] = mapped_column(String(64), default=None)
    distance_m: Mapped[float | None] = mapped_column(Float, default=None)
    used: Mapped[bool] = mapped_column(Boolean, default=False)
