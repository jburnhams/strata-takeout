"""Schema `unified` holds views (see `view.py`) and one small table: `identities`, who "me" is on each platform, which
`unified.my_writing` joins against. The rows come from a file the job passes to `strata-takeout-unified build --identities`
(never from this repo), so the code stays free of anyone's addresses or names."""

from sqlalchemy import Boolean, MetaData, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, MappedAsDataclass, mapped_column
from strata_python.db import NAMING_CONVENTION


class Base(MappedAsDataclass, DeclarativeBase):  # written out, not make_base(): ty cannot subclass a returned class
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class Identity(Base):
    """One way the owner shows up as an author.

    platform  `email` (a mail From), `googlechat`, `facebook`, `instagram`, or `*` for every platform that matches by that kind
    kind      `address` (compared lower-case with a From address or chat sender e-mail) or `name` (a display name / author,
              compared lower-case; for mail only a From that has no address and is labelled sent)
    value     stored lower-case
    work      rows matched through this identity are work writing (a column of the view, so they can be filtered out)"""

    __tablename__ = "identities"
    __table_args__ = (UniqueConstraint("platform", "kind", "value"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(16))
    value: Mapped[str] = mapped_column(Text)
    work: Mapped[bool] = mapped_column(Boolean, default=False)
