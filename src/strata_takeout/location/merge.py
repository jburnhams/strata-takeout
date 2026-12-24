"""Decide what counts: which recordings are copies of another, and which points make the one timeline."""

from datetime import UTC, datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .models import Point, Track

# Best first. A window of time takes its points from the best source that has any in it.
PRIORITY = ("garmin", "strava", "iphone-photos", "google-photos", "google-records", "google-activity")
# A position this vague (a cell tower, a town-sized area) never displaces another source.
VAGUE_METRES = 500
VAGUE = len(PRIORITY) + 1
WINDOW_SECONDS = 300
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
                if overlap > (end - start).total_seconds() / 2:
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
    rows = session.execute(
        select(Point.id, Point.source, Point.ext_id, Point.at, Point.accuracy_m).where(Point.account == account)
    ).all()
    best: dict[int, int] = {}
    live = []
    for r in rows:
        if (r.source, r.ext_id) in dropped:
            continue
        window = int(_utc(r.at).timestamp()) // WINDOW_SECONDS
        rank = PRIORITY.index(r.source) if r.source in PRIORITY else len(PRIORITY)
        if r.accuracy_m is not None and r.accuracy_m > VAGUE_METRES:
            rank += VAGUE
        best[window] = min(rank, best.get(window, rank))
        live.append((r.id, window, rank))
    used = [i for i, window, rank in live if best[window] == rank]
    session.execute(update(Point).where(Point.account == account).values(used=False))
    for i in range(0, len(used), 5000):
        session.execute(update(Point).where(Point.id.in_(used[i : i + 5000])).values(used=True))
    return session.scalar(select(func.count()).select_from(Point).where(Point.account == account, Point.used)) or 0
