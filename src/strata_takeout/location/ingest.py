"""Load one input of the `location` schema idempotently. The caller commits."""

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from strata_takeout.transactions import release

from . import codec, parse
from .models import Account, Point, Source, Track, Trip, Visit

BATCH = 5000


def account_of(session: Session, account: str) -> None:
    if session.get(Account, account) is None:
        session.add(Account(id=account))
        session.flush()


def unchanged(session: Session, account: str, source: str, key: str, size: int, mtime: int) -> bool:
    old = session.get(Source, (account, source, key))
    return old is not None and (old.size, old.mtime_ns) == (size, mtime)


def _record(session: Session, account: str, source: str, key: str, size: int, mtime: int, rows: int) -> None:
    old = session.get(Source, (account, source, key))
    if old is not None:
        session.delete(old)
        session.flush()
    session.add(Source(account=account, source=source, key=key, size=size, mtime_ns=mtime, rows=rows,
                       loaded_at=datetime.now(UTC)))  # fmt: skip


def _points(account: str, source: str, ext_id: str, fixes: Iterable[parse.Fix]) -> list[dict]:
    return [
        dict(
            account=account,
            source=source,
            ext_id=ext_id or f.ext_id,
            at=f.at,
            lat=f.lat,
            lon=f.lon,
            ele=f.ele,
            accuracy_m=f.accuracy_m,
            doubt=f.doubt,
            details=f.details,
            used=False,
        )
        for f in fixes
    ]


def _insert(session: Session, rows: list[dict]) -> None:
    for i in range(0, len(rows), BATCH):
        session.execute(insert(Point), rows[i : i + BATCH])


def _read(path: Path) -> tuple[list[parse.Recording], str | None]:
    try:
        return parse.activity_file(path), None
    except Exception as e:  # one broken file must not stop thousands; it is retried next run
        return [], type(e).__name__


def _parsed(paths: list[Path], workers: int) -> Iterator[tuple[list[parse.Recording], str | None]]:
    """Parsing FIT is slow and pure, so it runs in other processes; the database stays in this one."""
    if workers <= 1 or len(paths) < 2:
        yield from map(_read, paths)
        return
    with ProcessPoolExecutor(workers) as pool:
        for i in range(0, len(paths), workers * 4):  # bounded: parsed tracks are large
            yield from pool.map(_read, paths[i : i + workers * 4])


def activities(
    session: Session,
    account: str,
    source: str,
    root: Path,
    progress: Callable[[str], None] = lambda _: None,
    workers: int = 1,
) -> tuple[int, int, list[str]]:
    """Every activity file under `root`, one source row each: (files loaded, unchanged, unreadable names). Commits
    after each file, so a long first load that is stopped carries on where it was."""
    if not root.is_dir():
        raise FileNotFoundError(f"{source}: no folder {root}")
    account_of(session, account)
    sports = parse.strava_sports(root) if source == "strava" else {}
    loaded = same = 0
    bad: list[str] = []
    changed = []
    for path in parse.activity_files(root):
        st = path.stat()
        if unchanged(session, account, source, path.relative_to(root).as_posix(), st.st_size, st.st_mtime_ns):
            same += 1
        else:
            changed.append((path, st))
    release(session)  # parsing is slow: no transaction held meanwhile
    for (path, st), (recordings, error) in zip(changed, _parsed([p for p, _ in changed], workers)):
        key = path.relative_to(root).as_posix()
        if error:
            progress(f"{key}: {error}")
            bad.append(key)
            continue
        for old in (Track, Point):
            session.execute(
                delete(old).where(old.account == account, old.source == source, old.ext_id.in_([key, f"{key}#1"]))
            )
        rows = 0
        for n, rec in enumerate(recordings[:2]):  # a Garmin zip holds one file; a second is a split recording
            fixes = sorted(rec.fixes, key=lambda f: f.at)
            ext_id = key if n == 0 else f"{key}#{n}"
            session.add(Track(account=account, source=source, ext_id=ext_id, start_at=fixes[0].at, end_at=fixes[-1].at,
                              fixes=len(fixes), min_lat=min(f.lat for f in fixes), max_lat=max(f.lat for f in fixes),
                              min_lon=min(f.lon for f in fixes), max_lon=max(f.lon for f in fixes),
                              data=codec.pack(fixes), sport=sports.get(path.name) or rec.sport))  # fmt: skip
            _insert(session, _points(account, source, ext_id, parse.thin(fixes)))
            rows += len(fixes)
        _record(session, account, source, key, st.st_size, st.st_mtime_ns, rows)
        session.commit()  # a file is whole on its own, and nothing may stay open while the next one parses
        loaded += 1
        if loaded % 200 == 0:
            progress(f"{source}: {loaded} of {len(changed)} files")
    return loaded, same, bad


def replace_points(session: Session, account: str, source: str, key: str, fixes: Iterable[parse.Fix], size: int = 0,
                   mtime: int = 0) -> int:  # fmt: skip
    """Make `source`'s points exactly `fixes` (the first of each ext_id). The fixes are read in full first, with no
    transaction open: reading a photo library or a history over the network takes far longer than the server allows."""
    release(session)
    unique: dict[str, parse.Fix] = {}
    for f in fixes:
        unique.setdefault(f.ext_id, f)
    account_of(session, account)
    session.execute(delete(Point).where(Point.account == account, Point.source == source))
    rows = list(unique.values())
    for i in range(0, len(rows), BATCH):
        _insert(session, _points(account, source, "", rows[i : i + BATCH]))
    _record(session, account, source, key, size, mtime, len(rows))
    return len(rows)


def file_points(session: Session, account: str, source: str, files: list[Path],
                reader: Callable[[Path], Iterable[parse.Fix]], force: bool = False) -> int | None:  # fmt: skip
    """Points from a fixed list of files, skipped (None) when their total size and newest mtime are as last loaded.
    No files at all (a mistyped or unmounted folder) is an error, never an empty load."""
    if not files:
        raise FileNotFoundError(f"{source}: no input files")
    stats = [p.stat() for p in files]
    size, mtime = sum(s.st_size for s in stats), max((s.st_mtime_ns for s in stats), default=0)
    account_of(session, account)
    if not force and unchanged(session, account, source, "all", size, mtime):
        return None
    release(session)
    return replace_points(session, account, source, "all", (f for p in files for f in reader(p)), size, mtime)


def location_history(
    session: Session, account: str, roots: list[Path], force: bool = False
) -> tuple[int, int, int] | None:
    """Google's Location History from every Takeout folder given: (positions, visits, trips), None when unchanged."""
    raw, semantic = parse.location_history_files(roots)
    missing = [str(r) for r in roots if not r.is_dir()]
    if missing or not (raw or semantic):
        raise FileNotFoundError(f"google-records: no Location History under {', '.join(missing or map(str, roots))}")
    stats = [p.stat() for p in (*raw, *semantic)]
    size, mtime = sum(s.st_size for s in stats), max((s.st_mtime_ns for s in stats), default=0)
    account_of(session, account)
    if not force and unchanged(session, account, "google-records", "all", size, mtime):
        return None
    release(session)
    visits, trips = parse.semantic_history(semantic)  # all read before anything is replaced
    n = replace_points(session, account, "google-records", "all", parse.google_records(raw), size, mtime)
    _stays(session, account, "google-records", visits, trips)
    return n, len(visits), len(trips)


def _stays(session: Session, account: str, source: str, visits: list[dict], trips: list[dict]) -> None:
    for model, rows in ((Visit, visits), (Trip, trips)):
        session.execute(delete(model).where(model.account == account, model.source == source))
        for i in range(0, len(rows), BATCH):
            session.execute(
                insert(model), [dict(account=account, source=source, used=False, **r) for r in rows[i : i + BATCH]]
            )


def timeline_export(session: Session, account: str, path: Path, force: bool = False) -> tuple[int, int, int] | None:
    """The phone's Timeline export: (positions, visits, trips), None when unchanged."""
    st = path.stat()
    account_of(session, account)
    if not force and unchanged(session, account, "google-timeline", "all", st.st_size, st.st_mtime_ns):
        return None
    release(session)
    fixes, visits, trips = parse.timeline_export(path)
    n = replace_points(session, account, "google-timeline", "all", fixes, st.st_size, st.st_mtime_ns)
    _stays(session, account, "google-timeline", visits, trips)
    return n, len(visits), len(trips)
