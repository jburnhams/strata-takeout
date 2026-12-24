"""Decide what counts: which recordings are copies of another, and which points make the one timeline."""

from bisect import bisect_left
from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from strata_takeout.transactions import release

from .models import Point, Track, Trip, Visit

# Best first. A window of time takes its points from the best source that has any in it.
PRIORITY = (
    "garmin",
    "strava",
    "iphone-photos",
    "google-photos",
    "google-records",
    "google-timeline",
    "google-activity",
)
# A position this vague (a cell tower, a town-sized area), or doubtful, never displaces a sound one.
VAGUE_METRES = 500
VAGUE = len(PRIORITY) + 1
WINDOW_SECONDS = 300
# Millions of points are read and marked in pieces: the server cancels a statement that runs for two minutes.
PAGE = 100_000
BATCH = 5000
_FAMILIES = {"run": ("run",), "ride": ("ride", "cycl", "bik"), "swim": ("swim",), "walk": ("walk", "hik")}


def family(sport: str | None) -> str | None:
    s = (sport or "").lower()
    return next((name for name, words in _FAMILIES.items() if any(w in s for w in words)), None)


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at  # SQLite gives naive datetimes back


def duplicates(session: Session, account: str) -> int:
    """Recordings that spend more than half their time inside another of the same sport family (a second watch, or the
    same activity from two services): the better source, then the longer one, is kept."""
    rows = session.execute(
        select(Track.id, Track.source, Track.sport, Track.start_at, Track.end_at).where(Track.account == account)
    ).all()

    def rank(r):
        order = PRIORITY.index(r.source) if r.source in PRIORITY else len(PRIORITY)
        return order, -(r.end_at - r.start_at).total_seconds(), r.id

    kept: dict[int, list] = {}  # day number -> kept recordings touching it
    copies: dict[int, int] = {}
    for r in sorted(rows, key=rank):
        start, end = _utc(r.start_at), _utc(r.end_at)
        days = range(start.toordinal(), end.toordinal() + 1)
        for day in days:
            for k in kept.get(day, []):
                fam, other = family(r.sport), family(k.sport)
                if fam and other and fam != other:
                    continue
                overlap = (min(end, _utc(k.end_at)) - max(start, _utc(k.start_at))).total_seconds()
                inside = end == start and _utc(k.start_at) <= start <= _utc(k.end_at)  # a single fix has no length
                if inside or overlap > (end - start).total_seconds() / 2:
                    copies[r.id] = k.id
                    break
            if r.id in copies:
                break
        else:
            for day in days:
                kept.setdefault(day, []).append(r)
    session.execute(update(Track).where(Track.account == account).values(duplicate_of=None))
    for copy, original in copies.items():
        session.execute(update(Track).where(Track.id == copy).values(duplicate_of=original))
    return len(copies)


def timeline(session: Session, account: str) -> int:
    """Set `used` on the points of the merged timeline; returns how many there are."""
    dropped = {
        (r.source, r.ext_id)
        for r in session.execute(
            select(Track.source, Track.ext_id).where(Track.account == account, Track.duplicate_of.is_not(None))
        )
    }
    best: dict[int, int] = {}
    live: list[tuple[int, int, int, bool]] = []  # id, window, rank, marked used now
    stale: list[int] = []  # marked used, but now part of a dropped recording
    last = 0
    while rows := session.execute(
        select(Point.id, Point.source, Point.ext_id, Point.at, Point.accuracy_m, Point.doubt, Point.used)
        .where(Point.account == account, Point.id > last)
        .order_by(Point.id)
        .limit(PAGE)
    ).all():
        release(session)  # nothing stays open while a page is weighed
        last = rows[-1].id
        for r in rows:
            if (r.source, r.ext_id) in dropped:
                if r.used:
                    stale.append(r.id)
                continue
            window = int(_utc(r.at).timestamp()) // WINDOW_SECONDS
            rank = PRIORITY.index(r.source) if r.source in PRIORITY else len(PRIORITY)
            if (r.accuracy_m is not None and r.accuracy_m > VAGUE_METRES) or r.doubt:
                rank += VAGUE
            best[window] = min(rank, best.get(window, rank))
            live.append((r.id, window, rank, r.used))
    on = [i for i, window, rank, used in live if best[window] == rank and not used]
    off = stale + [i for i, window, rank, used in live if best[window] != rank and used]
    for ids, value in ((off, False), (on, True)):  # only the points that change, a batch at a time
        for i in range(0, len(ids), BATCH):
            session.execute(update(Point).where(Point.id.in_(ids[i : i + BATCH])).values(used=value))
            session.commit()
    return session.scalar(select(func.count()).select_from(Point).where(Point.account == account, Point.used)) or 0


def stays(session: Session, account: str) -> int:
    """Pick the visits and trips that count: the phone export's, plus Location History's wherever the export has nothing
    at that time. The export names no places, so it takes names from Location History by place id. Returns the visits."""
    names = {
        r.place_id: (r.name, r.address)
        for r in session.execute(
            select(Visit.place_id, Visit.name, Visit.address).where(
                Visit.account == account, Visit.source == "google-records", Visit.name.is_not(None)
            )
        )
        if r.place_id
    }
    for v in session.scalars(select(Visit).where(Visit.account == account, Visit.source == "google-timeline")):
        if v.place_id in names:
            v.name, v.address = names[v.place_id]
    for model in (Visit, Trip):
        rows = session.execute(
            select(model.id, model.source, model.start_at, model.end_at).where(model.account == account)
        ).all()
        primary = sorted((_utc(r.start_at), _utc(r.end_at)) for r in rows if r.source == "google-timeline")
        starts = [a for a, _ in primary]
        latest: list[datetime] = []  # the latest end among the first n, as entries can nest
        for _, end in primary:
            latest.append(max(end, latest[-1]) if latest else end)

        def covered(a: datetime, b: datetime) -> bool:
            n = bisect_left(starts, b)
            return n > 0 and latest[n - 1] > a

        used = [r.id for r in rows if r.source == "google-timeline" or not covered(_utc(r.start_at), _utc(r.end_at))]
        session.execute(update(model).where(model.account == account).values(used=False))
        for i in range(0, len(used), 5000):
            session.execute(update(model).where(model.id.in_(used[i : i + 5000])).values(used=True))
    session.flush()
    return (
        session.scalar(select(func.count()).select_from(Visit).where(Visit.account == account, Visit.used.is_(True)))
        or 0
    )
