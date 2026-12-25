"""Stays and journeys worked out from the merged timeline, whatever recorded it.

An activity (a track that is not a copy of another) is one journey, however often it stops. The time between activities
is cut from the points: a stay is `STAY_SECONDS` or more within `STAY_METRES`, what lies between two stays is a journey,
and `GAP_SECONDS` without a point while the place changed is a gap, which is never drawn as a route."""

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import chain, groupby, islice
from math import asin, cos, radians, sin, sqrt
from operator import itemgetter

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from strata_takeout.transactions import release

from .merge import PAGE, VAGUE_METRES, _utc
from .models import Journey, Point, Stay, Track, Trip, Visit

STAY_METRES = 150
STAY_SECONDS = 300
GAP_SECONDS = 1800
MIN_JOURNEY_METRES = 250  # less than this from where it began is jitter around a place
SPIKE_METRES = 500
FLIGHT_METRES = 150_000  # nothing shorter is called a flight: positions jumping about look just as fast
FLIGHT_SPEED = 70  # m/s on average over a long way, which nothing on the ground keeps up
ON_FOOT = {"walking": 5, "hiking": 5, "running": 7, "cycling": 20}  # m/s, the most each averages
SPIKE_SPEED = 50  # m/s, 180 km/h
ASTRAY_SPEED = 100  # m/s: this far from a recording's own positions is somewhere else altogether
SPIKE_RUN = 20  # positions: more than this in one spot is somewhere really visited
JUMP_METRES = 1000  # nearer than this a position is never called impossible: it is just rough
IMPOSSIBLE_SPEED = 350  # m/s, faster than an airliner
OURS = ("jump", "off-track")  # the doubts this step sets, and takes back before it looks again


@dataclass
class Fix:
    at: datetime
    lat: float
    lon: float
    source: str
    id: int = 0
    ext: str = ""


@dataclass
class Segment:
    kind: str  # stay, journey or gap
    fixes: list[Fix] = field(default_factory=list)


def metres(a: Fix, b: Fix) -> float:
    p, q = radians(a.lat), radians(b.lat)
    h = sin((q - p) / 2) ** 2 + cos(p) * cos(q) * sin(radians(b.lon - a.lon) / 2) ** 2
    return 12_742_000 * asin(min(1.0, sqrt(h)))


def length(fixes: Sequence[Fix]) -> float:
    return sum(metres(a, b) for a, b in zip(fixes, fixes[1:]))


def seconds(a: Fix, b: Fix) -> float:
    return (b.at - a.at).total_seconds()


def despike(fixes: Iterable[Fix], dropped: list[int] | None = None) -> Iterator[Fix]:
    """Leave out, and note in `dropped`, a wild position: one that leaps away and comes straight back, faster than
    anything on the ground. A wild position is often repeated a few times before the right one returns."""
    before: Fix | None = None
    run: list[Fix] = []  # consecutive positions at one spot, not yet judged
    for f in fixes:
        if run and len(run) < SPIKE_RUN and metres(run[0], f) <= SPIKE_METRES:
            run.append(f)
            continue
        if run:
            if before is not None and _spike(before, run, f):
                if dropped is not None:
                    dropped += [r.id for r in run]
            else:
                yield from run
                before = run[-1]
        run = [f]
    yield from run


def _spike(before: Fix, run: Sequence[Fix], after: Fix) -> bool:
    out, back = metres(before, run[0]), metres(run[-1], after)
    if out <= SPIKE_METRES or metres(before, after) >= out / 3:
        return False
    fast = [out / max(seconds(before, run[0]), 1) > SPIKE_SPEED, back / max(seconds(run[-1], after), 1) > SPIKE_SPEED]
    return any(fast) if len(run) == 1 else all(fast)  # staying a while there takes more to disbelieve


def impossible(a: Fix, b: Fix) -> bool:
    away = metres(a, b)
    return away > JUMP_METRES and away / max(seconds(a, b), 1) > IMPOSSIBLE_SPEED


def possible(fixes: Iterable[Fix], jumped: list[int]) -> Iterator[Fix]:
    """Leave out, and note in `jumped`, positions that could not be so: unreachable from the one before, or one that
    could just be reached (after a long silence) but that the next cannot be reached from."""
    stream = iter(fixes)
    head = list(islice(stream, 3))
    if len(head) == 3 and impossible(head[0], head[1]) and not impossible(head[1], head[2]):
        jumped.append(head.pop(0).id)  # the first was the wild one: the two after it agree
    before: Fix | None = None
    held: Fix | None = None
    for f in chain(head, stream):
        if held is not None and impossible(held, f):
            back = before is not None and not impossible(before, f) and metres(before, f) < metres(before, held)
            if not back:
                jumped.append(f.id)
                continue
            jumped.append(held.id)  # it was the one out of place
        elif held is not None:
            yield held
            before = held
        held = f
    if held is not None:
        yield held


def on_track(
    fixes: Sequence[Fix],
    source: str,
    ext: str,
    recorded: set[tuple[str, str]],
    anchor: Fix | None = None,
    jumped: list[int] | None = None,
) -> tuple[list[Fix], list[int]]:
    """An activity's own positions, which are its route, and the ids of stray positions somewhere else altogether
    (another person's photo, say). Another recording's positions are never strays: two can overlap far apart. With too
    few of its own, those of no other recording are the route too."""
    own = [f for f in fixes if (f.source, f.ext) == (source, ext)]
    wild: set[int] = set()
    if own:  # `anchor`, where the account was before the activity, shows up a wild first position
        start = [anchor] if anchor else []
        kept = list(despike(possible([*start, *own], [])))  # and lone leaps out and straight back
        good = {f.id for f in kept}
        wild = {f.id for f in own} - good  # never the anchor: its own stretch of the timeline judges it
        own = [f for f in own if f.id in good]
        fixes = [f for f in fixes if f.id not in wild]
        if jumped is not None:
            jumped += sorted(wild)
    if len(own) < 2:  # still none of another recording's
        return [f for f in fixes if (f.source, f.ext) == (source, ext) or (f.source, f.ext) not in recorded], []
    at = [f.at for f in own]
    off = []
    for f in fixes:
        if (f.source, f.ext) in recorded:
            continue
        i = bisect_right(at, f.at)
        near = min(own[max(i - 1, 0) : i + 1], key=lambda o: abs(seconds(o, f)))
        away = metres(near, f)
        if away > JUMP_METRES and away / max(abs(seconds(near, f)), 1) > ASTRAY_SPEED:
            off.append(f.id)
    return own, off


def segments(fixes: Iterable[Fix], dropped: list[int] | None = None) -> Iterator[Segment]:
    """Cut time-ordered fixes into stays, journeys and gaps. A journey starts at the last fix of the stay before it and
    ends at the first fix of the stay after it."""
    moving: list[Fix] = []  # since the last stay or gap
    near: list[Fix] = []  # the latest fixes, all within STAY_METRES of the first
    stay: Segment | None = None

    def journey(upto: list[Fix]) -> Iterator[Segment]:
        if len(upto) > 1 and max(metres(upto[0], f) for f in upto) >= MIN_JOURNEY_METRES:
            yield Segment("journey", list(upto))

    def settle() -> Iterator[Segment]:
        """`near` has ended: was it a stay?"""
        nonlocal stay, moving
        if near and seconds(near[0], near[-1]) >= STAY_SECONDS:
            went = [*moving, near[0]]
            away = list(journey(went))
            if stay is not None and not away and metres(stay.fixes[0], near[0]) <= STAY_METRES * 2:
                stay.fixes += near  # the same stay, after some jitter
            else:
                if stay is not None:
                    yield stay
                yield from away
                stay = Segment("stay", list(near))
            moving = [near[-1]]
        else:
            moving += near

    for f in despike(fixes, dropped):
        last = near[-1] if near else None
        if last is not None and seconds(last, f) > GAP_SECONDS and metres(last, f) > STAY_METRES:
            yield from settle()
            if stay is not None:
                yield stay
                stay = None
            yield from journey(moving)
            yield Segment("gap", [last, f])
            moving, near = [], [f]
            continue
        if near and metres(near[0], f) > STAY_METRES:
            yield from settle()
            near = []
        near.append(f)
    yield from settle()
    if stay is not None:
        yield stay
    yield from journey(moving)


def sport_mode(sport: str | None) -> str | None:
    s = (sport or "").lower()
    for mode, words in (("running", ("run",)), ("cycling", ("cycl", "rid", "bik")), ("swimming", ("swim",)),
                        ("walking", ("walk",)), ("hiking", ("hik",))):  # fmt: skip
        if any(w in s for w in words):
            return mode
    return s if s and not s.isdigit() else None


def speed_mode(fixes: Sequence[Fix]) -> str:
    speeds = sorted(metres(a, b) / seconds(a, b) for a, b in zip(fixes, fixes[1:]) if seconds(a, b) > 0)
    if not speeds:
        return "unknown"
    fast = speeds[int(len(speeds) * 0.85)]
    if fast > 80:
        return "flying" if metres(fixes[0], fixes[-1]) >= FLIGHT_METRES else "unknown"
    if fast >= 7:
        return "vehicle"
    return "walking" if fast < 2.5 else "unknown"


def sensible(mode: str, fixes: Sequence[Fix], metres_gone: float) -> str:
    """`mode` if the journey's speed allows it, else what the speed says. For labels nobody chose by hand."""
    took = max(seconds(fixes[0], fixes[-1]), 1)
    straight = metres(fixes[0], fixes[-1])
    if straight >= FLIGHT_METRES and FLIGHT_SPEED < straight / took <= IMPOSSIBLE_SPEED:
        return "flying"
    if metres_gone > JUMP_METRES and metres_gone / took > ON_FOOT.get(mode, float("inf")):
        return "vehicle"
    return mode


class _Spans:
    """Which of some time spans overlap another; spans may overlap each other."""

    def __init__(self, spans: Iterable[tuple[datetime, datetime, object]]):
        self.spans = sorted(spans, key=lambda s: s[0])
        self.latest: list[datetime] = []
        for _, end, _ in self.spans:
            self.latest.append(max(end, self.latest[-1]) if self.latest else end)

    def over(self, start: datetime, end: datetime) -> list[tuple[float, datetime, datetime, object]]:
        lo, hi = 0, len(self.spans)
        while lo < hi:
            mid = (lo + hi) // 2
            lo, hi = (mid + 1, hi) if self.spans[mid][0] < end else (lo, mid)
        found = []
        for i in range(lo - 1, -1, -1):
            if self.latest[i] <= start:
                break
            a, b, value = self.spans[i]
            shared = (min(b, end) - max(a, start)).total_seconds()
            if shared > 0:
                found.append((shared, a, b, value))
        return sorted(found, key=lambda f: f[1])


def _sound(session: Session, account: str) -> Iterator[Fix]:
    """The timeline's trustworthy positions in time order, a page at a time, nothing left open between pages."""
    last: tuple[datetime, int] | None = None
    while True:
        q = select(Point.id, Point.at, Point.lat, Point.lon, Point.source, Point.ext_id).where(
            Point.account == account,
            Point.used,
            Point.doubt.is_(None) | Point.doubt.in_(OURS),
            (Point.accuracy_m.is_(None)) | (Point.accuracy_m <= VAGUE_METRES),
        )
        if last:
            q = q.where((Point.at > last[0]) | ((Point.at == last[0]) & (Point.id > last[1])))
        rows = session.execute(q.order_by(Point.at, Point.id).limit(PAGE)).all()
        release(session)
        if not rows:
            return
        last = (rows[-1].at, rows[-1].id)
        for r in rows:
            yield Fix(_utc(r.at), r.lat, r.lon, r.source, r.id, r.ext_id)


def _mark(session: Session, account: str, found: dict[str, list[int]]) -> None:
    """Doubt these positions, so that routes drawn from the timeline leave them out too. Nothing is removed."""
    session.execute(update(Point).where(Point.account == account, Point.doubt.in_(OURS)).values(doubt=None))
    for doubt, ids in found.items():
        for i in range(0, len(ids), PAGE):
            session.execute(update(Point).where(Point.id.in_(ids[i : i + PAGE])).values(doubt=doubt))


def rebuild(session: Session, account: str) -> tuple[int, int]:
    """Replace the account's stays and journeys; returns how many journeys (gaps not counted) and stays."""
    tracks = session.execute(
        select(Track.id, Track.sport, Track.start_at, Track.end_at, Track.source, Track.ext_id).where(
            Track.account == account, Track.duplicate_of.is_(None)
        )
    ).all()
    trips = _Spans(
        (_utc(t.start_at), _utc(t.end_at), t.mode)
        for t in session.execute(
            select(Trip.start_at, Trip.end_at, Trip.mode).where(Trip.account == account, Trip.used)
        )
    )
    visits = _Spans(
        (_utc(v.start_at), _utc(v.end_at), (v.name, v.place_id, v.kind))
        for v in session.execute(
            select(Visit.start_at, Visit.end_at, Visit.name, Visit.place_id, Visit.kind).where(
                Visit.account == account, Visit.used
            )
        )
    )
    activities = _Spans((_utc(t.start_at), _utc(t.end_at), t.id) for t in tracks if t.end_at > t.start_at)
    inside: dict[object, list[Fix]] = {}
    anchors: dict[object, Fix] = {}

    begins = sorted(s[0] for s in activities.spans)

    def outside() -> Iterator[tuple[int, Fix]]:
        """The fixes no activity covers, numbered by how many activities began before each."""
        last: Fix | None = None
        for f in _sound(session, account):
            # a moment either side, so the fix at an activity's very start or end is the activity's
            during = activities.over(f.at - timedelta(microseconds=1), f.at + timedelta(microseconds=1))
            for d in during:
                if d[3] not in inside and last is not None:
                    anchors[d[3]] = last
                inside.setdefault(d[3], []).append(f)
            if not during:
                last = f
                yield bisect_right(begins, f.at), f

    journeys: list[Journey] = []
    stays: list[Stay] = []

    def journey(kind: str, fixes: Sequence[Fix], start: datetime, end: datetime, track=None) -> Journey:
        legs = [{"mode": m, "start": a.isoformat(), "end": b.isoformat()} for _, a, b, m in trips.over(start, end) if m]
        mode = sport_mode(track.sport) if track else None
        mode_from = "activity" if mode else None
        if mode is None:
            covered: dict[str, float] = {}
            for shared, _, _, m in trips.over(start, end):
                if m and str(m).lower() not in ("unknown", ""):
                    name = str(m).lower().removeprefix("in_").removeprefix("in ").replace("_", " ")
                    covered[name] = covered.get(name, 0) + shared
            best = max(covered, key=covered.__getitem__, default=None)
            if best and covered[best] >= 0.3 * (end - start).total_seconds():
                mode, mode_from = best, "google"
            else:
                mode, mode_from = speed_mode(fixes), "speed"
        first, final = fixes[0], fixes[-1]
        gone = metres(first, final) if kind == "gap" else length(fixes)
        if mode_from != "activity" and (better := sensible(mode, fixes, gone)) != mode:
            mode, mode_from = better, "speed"
        return Journey(
            account=account, kind=kind, start_at=start, end_at=end, start_lat=first.lat, start_lon=first.lon,
            end_lat=final.lat, end_lon=final.lon, distance_m=gone,
            fixes=len(fixes), mode=mode, mode_from=mode_from, track_id=track.id if track else None,
            sources=sorted({f.source for f in fixes}), legs=legs or None,
        )  # fmt: skip

    def stay(fixes: Sequence[Fix]) -> Stay:
        start, end = fixes[0].at, fixes[-1].at
        known = max(visits.over(start, end), key=lambda v: v[0], default=None)
        name, place_id, label = known[3] if known else (None, None, None)  # type: ignore[misc]
        return Stay(
            account=account, start_at=start, end_at=end, lat=sum(f.lat for f in fixes) / len(fixes),
            lon=sum(f.lon for f in fixes) / len(fixes), name=name, place_id=place_id, label=label,
        )  # fmt: skip

    # nothing joins up across an activity: the stay before a run ends where the run begins
    jumped: list[int] = []
    astray: list[int] = []
    cut = (
        seg
        for _, part in groupby(outside(), key=itemgetter(0))
        for seg in segments(possible((f for _, f in part), jumped), jumped)
    )
    for seg in cut:
        if seg.kind == "stay":
            stays.append(stay(seg.fixes))
        else:
            journeys.append(journey(seg.kind, seg.fixes, seg.fixes[0].at, seg.fixes[-1].at))
    recorded = {(t.source, t.ext_id) for t in tracks}
    for t in tracks:
        fixes, off = on_track(inside.get(t.id, []), t.source, t.ext_id, recorded, anchors.get(t.id), jumped)
        astray += off
        if len(fixes) > 1:
            journeys.append(journey("journey", fixes, _utc(t.start_at), _utc(t.end_at), t))
    _mark(session, account, {"jump": jumped, "off-track": astray})
    session.execute(delete(Journey).where(Journey.account == account))
    session.execute(delete(Stay).where(Stay.account == account))
    session.add_all([*journeys, *stays])
    session.flush()
    count = select(func.count()).select_from(Journey).where(Journey.account == account, Journey.kind == "journey")
    return session.scalar(count) or 0, len(stays)
