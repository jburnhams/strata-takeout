"""Readers: each turns one kind of export into `Recording`s (tracks) or `Fix`es (single positions)."""

import csv
import gzip
import html
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from xml.etree import ElementTree

THIN_SECONDS = 30


@dataclass(frozen=True)
class Fix:
    at: datetime
    lat: float
    lon: float
    ele: float | None = None
    accuracy_m: float | None = None
    ext_id: str = ""
    doubt: str | None = None
    details: dict | None = None


@dataclass(frozen=True)
class Recording:
    fixes: list[Fix]
    sport: str | None = None


def valid(lat: float | None, lon: float | None) -> bool:
    """A real position: in range, finite, and not the (0, 0) that exports write for "none"."""
    if lat is None or lon is None or not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    return abs(lat) <= 90 and abs(lon) <= 180 and (abs(lat) > 1e-6 or abs(lon) > 1e-6)


def height(value: object) -> float | None:
    """An elevation that means something (files hold NaN and garbage, which the track codec cannot store)."""
    if isinstance(value, (int, float)) and math.isfinite(value) and -1000 < value < 100_000:
        return float(value)
    return None


def thin(fixes: list[Fix], seconds: int = THIN_SECONDS) -> list[Fix]:
    """The first fix of each `seconds` window, plus the last one."""
    out: list[Fix] = []
    for f in fixes:
        if not out or (f.at - out[-1].at).total_seconds() >= seconds:
            out.append(f)
    if fixes and out[-1] is not fixes[-1]:
        out.append(fixes[-1])
    return out


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        at = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def _num(text: str | None) -> float | None:
    try:
        return float(text) if text else None
    except ValueError:
        return None


# --- activity files -------------------------------------------------------------------------------


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml_fixes(data: bytes) -> Recording:
    """GPX `trkpt` or TCX `Trackpoint` elements; route points and waypoints are plans, not positions, and are ignored."""
    if b"<!DOCTYPE" in data[:2000]:
        raise ValueError("XML with a DTD is refused")
    root = ElementTree.fromstring(data.lstrip())
    fixes, sport = [], None
    for el in root.iter():
        name = _local(el.tag)
        if name == "Activity" and el.get("Sport"):
            sport = el.get("Sport")
        elif name == "type" and el.text and sport is None:
            sport = el.text.strip()
        elif name in ("trkpt", "Trackpoint"):
            kids = {_local(c.tag): c for c in el.iter() if c is not el}
            if name == "trkpt":
                lat, lon, ele_key = _num(el.get("lat")), _num(el.get("lon")), "ele"
            else:
                lat = _num(kids["LatitudeDegrees"].text) if "LatitudeDegrees" in kids else None
                lon = _num(kids["LongitudeDegrees"].text) if "LongitudeDegrees" in kids else None
                ele_key = "AltitudeMeters"
            when = kids.get("time", kids.get("Time"))
            at = _time(when.text if when is not None else None)
            if at is not None and valid(lat, lon):
                ele = kids.get(ele_key)
                fixes.append(Fix(at, lat, lon, height(_num(ele.text)) if ele is not None else None))
    return Recording(fixes, sport)


_SEMICIRCLE = 180 / 2**31


def _fit_fixes(data: bytes) -> Recording:
    import fitdecode  # pyright: ignore[reportMissingImports]

    fixes, sport = [], None
    with fitdecode.FitReader(io.BytesIO(data), check_crc=fitdecode.CrcCheck.DISABLED) as fit:
        for frame in fit:
            if not isinstance(frame, fitdecode.FitDataMessage):
                continue
            if frame.name in ("sport", "session") and sport is None:
                sport = str(frame.get_value("sport", fallback="") or "") or None
            if frame.name != "record":
                continue
            at = frame.get_value("timestamp", fallback=None)
            lat, lon = frame.get_value("position_lat", fallback=None), frame.get_value("position_long", fallback=None)
            if not isinstance(at, datetime) or lat is None or lon is None:
                continue
            lat, lon = lat * _SEMICIRCLE, lon * _SEMICIRCLE
            if not valid(lat, lon):
                continue
            ele = frame.get_value("enhanced_altitude", fallback=None)
            if ele is None:
                ele = frame.get_value("altitude", fallback=None)
            fixes.append(Fix(at.astimezone(UTC), lat, lon, height(ele)))
    return Recording(fixes, sport)


def activity_file(path: Path) -> list[Recording]:
    """Recordings of one activity file: .fit, .gpx, .tcx, each optionally .gz, or a .zip holding them (Garmin's)."""

    def one(name: str, data: bytes) -> list[Recording]:
        name = name.lower()
        if name.endswith(".gz"):
            return one(name[:-3], gzip.decompress(data))
        if name.endswith(".fit"):
            return [_fit_fixes(data)]
        if name.endswith((".gpx", ".tcx")):
            return [_xml_fixes(data)]
        return []

    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            return [r for n in sorted(z.namelist()) for r in one(n, z.read(n)) if r.fixes]
    return [r for r in one(path.name, path.read_bytes()) if r.fixes]


def activity_files(root: Path) -> list[Path]:
    suffixes = (".fit", ".gpx", ".tcx", ".fit.gz", ".gpx.gz", ".tcx.gz", ".zip")
    return sorted(p for p in root.rglob("*") if p.is_file() and p.name.lower().endswith(suffixes))


def strava_sports(root: Path) -> dict[str, str]:
    """Activity file name to type, from the `activities.csv` beside (or above) the activities folder."""
    for folder in (root, root.parent):
        listing = folder / "activities.csv"
        if listing.is_file():
            with listing.open(newline="", encoding="utf-8") as f:
                return {
                    os.path.basename(r.get("Filename") or ""): r.get("Activity Type") or ""
                    for r in csv.DictReader(f)
                    if r.get("Filename")
                }
    return {}


# --- Google Photos sidecars -----------------------------------------------------------------------


def photo_sidecar(path: Path) -> Fix | None:
    """The position of one Google Photos `.json` sidecar, whoever took it. `doubt` says why it may not be where the
    owner was: another person's album or partner sharing, or a position nothing but Google put there."""
    try:
        d = json.loads(path.read_bytes())
        taken = datetime.fromtimestamp(int(d["photoTakenTime"]["timestamp"]), UTC)
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        return None
    origin = d.get("googlePhotosOrigin") or {}
    exif, shown = d.get("geoDataExif") or {}, d.get("geoData") or {}
    from_camera = valid(exif.get("latitude"), exif.get("longitude"))
    geo = exif if from_camera else shown
    if not valid(geo.get("latitude"), geo.get("longitude")):
        return None
    doubt = None
    if "fromSharedAlbum" in origin:
        doubt = "shared-album"
    elif "fromPartnerSharing" in origin:
        doubt = "partner-sharing"
    elif not from_camera and "mobileUpload" not in origin:
        doubt = "placed-by-google"
    url = str(d.get("url") or "")
    ext = url.rsplit("/", 1)[-1] or f"{d.get('title', path.name)}@{int(taken.timestamp())}"
    details = dict(
        file=str(path), title=d.get("title"), url=url or None, origin=sorted(origin),
        device=(origin.get("mobileUpload") or {}).get("deviceType"), position="camera" if from_camera else "google",
    )  # fmt: skip
    return Fix(taken, geo["latitude"], geo["longitude"], geo.get("altitude") or None, ext_id=ext, doubt=doubt,
               details=details)  # fmt: skip


def cameras(root: Path) -> dict[str, dict]:
    """Make and model of every picture and video under `root`, by path, when `exiftool` is installed (else none)."""
    tool = shutil.which("exiftool")
    if tool is None:
        return {}
    args = [tool, "-r", "-fast2", "-q", "-q", "-f", "--ext", "json", "-if", "$Make or $Model",
            "-p", "$Directory/$FileName\t$Make\t$Model", str(root)]  # fmt: skip
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=3600)
    except subprocess.TimeoutExpired:
        print("exiftool: timed out, positions go in without camera details", file=sys.stderr)
        return {}
    if done.returncode not in (0, 1, 2):  # 1: some files unreadable; 2: some skipped by the -if
        print(f"exiftool: exit {done.returncode}: {done.stderr[:500]}", file=sys.stderr)
    out = done.stdout
    found = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            found[os.path.normpath(parts[0])] = {
                "make": parts[1].strip("- ") or None,
                "model": parts[2].strip("- ") or None,
            }
    return found


def with_camera(fix: Fix, found: dict[str, dict]) -> Fix:
    """The fix with the camera of the file beside its sidecar (same folder, the sidecar's `title`)."""
    d = fix.details or {}
    if not d.get("file") or not d.get("title"):
        return fix
    camera = found.get(os.path.normpath(os.path.join(os.path.dirname(d["file"]), d["title"])))
    return replace(fix, details={**d, **camera}) if camera else fix


# --- iPhone Photos.sqlite -------------------------------------------------------------------------

_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)


def iphone_photos(db: Path) -> Iterator[Fix]:
    """Every positioned item of the camera roll. Those the phone's own camera did not take are marked as doubtful."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        camera = "ZEXTENDEDATTRIBUTES" in tables
        query = (
            "SELECT a.ZUUID, a.ZDATECREATED, a.ZLATITUDE, a.ZLONGITUDE, x.ZIMPORTEDBY, "
            + ("e.ZCAMERAMAKE, e.ZCAMERAMODEL " if camera else "NULL, NULL ")
            + "FROM ZASSET a LEFT JOIN ZADDITIONALASSETATTRIBUTES x ON x.ZASSET = a.Z_PK "
            + ("LEFT JOIN ZEXTENDEDATTRIBUTES e ON e.ZASSET = a.Z_PK " if camera else "")
            + "WHERE a.ZLATITUDE IS NOT NULL AND a.ZDATECREATED IS NOT NULL"
        )
        for uuid, created, lat, lon, by, make, model in con.execute(query):
            if valid(lat, lon) and lat != -180:
                yield Fix(_APPLE_EPOCH + timedelta(seconds=created), lat, lon, ext_id=uuid,
                          doubt=None if by in (1, 2) else "not-this-camera",
                          details={"imported_by": by, "make": make, "model": model})  # fmt: skip
    finally:
        con.close()


# --- Google My Activity ---------------------------------------------------------------------------

_CENTER = re.compile(r"center=(-?\d+\.\d+)(?:,|%2C)(-?\d+\.\d+)(?:&zoom=(\d+))?")
_PLACE = re.compile(r"[?&]query=(-?\d+\.\d+)(?:,|%2C)(-?\d+\.\d+)")  # "this place": no zoom, a point
PLACE_METRES = 100.0
_WHEN = re.compile(r"(\d{1,2}) (\w{3})\w* (\d{4}), (\d\d:\d\d:\d\d) (GMT|BST|UTC)([+-]\d\d:\d\d)?")
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _activity_time(text: str) -> datetime | None:
    m = _WHEN.search(text)
    if not m or m[2] not in _MONTHS:
        return None
    hours = 1 if m[5] == "BST" else 0
    if m[6]:
        hours = int(m[6][:3])
    clock = datetime.strptime(m[4], "%H:%M:%S")
    local = datetime(int(m[3]), _MONTHS.index(m[2]) + 1, int(m[1]), clock.hour, clock.minute, clock.second,
                     tzinfo=timezone(timedelta(hours=hours)))  # fmt: skip
    return local.astimezone(UTC)


def google_activity(path: Path) -> Iterator[Fix]:
    """Every entry of a `My Activity.html` with a "Locations" section: the map link there is an area (its zoom level says
    how roughly) or a place. Those not from the device or Location History (saved home/work, guesses) are doubtful. Map
    links in the entry's own title are what was looked at, not positions, and are left out."""
    text = path.read_text(encoding="utf-8", errors="replace")
    for n, cell in enumerate(text.split('<div class="outer-cell')[1:]):
        if "<b>Locations:</b>" not in cell:
            continue
        head, tail = cell.split("<b>Locations:</b>", 1)
        tail = html.unescape(tail.split("<b>", 1)[0])
        said = re.search(r"(From your [^<]+?|Based on your past activity)\s*(?:<|$)", tail)
        basis = said[1].strip() if said else None
        doubt = None if basis in ("From your device", "From your Location History") else "not-the-device"
        m, at = _CENTER.search(tail), _activity_time(head.replace(" ", " ").replace(" ", " "))
        place = _PLACE.search(tail) if m is None else None
        found = m or place
        if found is None or at is None or not valid(float(found[1]), float(found[2])):
            continue
        metres = PLACE_METRES if m is None else float(round(20_000_000 / 2 ** int(m[3] or 12)))
        yield Fix(at, float(found[1]), float(found[2]), accuracy_m=metres,
                  ext_id=f"{path.parent.name}:{int(at.timestamp())}:{n}", doubt=doubt,
                  details={"page": path.parent.name, "entry": n, "basis": basis})  # fmt: skip


# --- Google Location History (the server-side kind Takeout gave until Timeline moved to the phone) -------------------

_ARRAY = re.compile(r'"locations"\s*:\s*\[')


def _objects(path: Path, chunk: int = 1 << 20) -> Iterator[dict]:
    """The objects of the `locations` array one at a time: these files run to hundreds of megabytes."""
    decoder = json.JSONDecoder()
    with path.open(encoding="utf-8") as f:
        buf = f.read(chunk)
        m = _ARRAY.search(buf)
        if m is None:
            return
        pos = m.end()
        while True:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos < len(buf) and buf[pos] == "]":
                return
            try:
                obj, pos = decoder.raw_decode(buf, pos)
            except ValueError:
                more = f.read(chunk)
                if not more:
                    raise
                buf, pos = buf[pos:] + more, 0
                continue
            yield obj


def _e7(d: dict, lat: str = "latitudeE7", lon: str = "longitudeE7") -> tuple[float, float] | None:
    a, o = d.get(lat), d.get(lon)
    if a is None or o is None:
        return None
    a, o = a / 1e7, o / 1e7
    return (a, o) if valid(a, o) else None


def _stamp(d: dict, key: str, ms: str) -> datetime | None:
    if d.get(ms):
        return datetime.fromtimestamp(int(d[ms]) / 1000, UTC)
    return _time(d.get(key))


def google_records(files: list[Path]) -> Iterator[Fix]:
    """Every position of every copy of Records.json (or the older Location History.json) together: an older export can
    hold what was later deleted. The same moment from the same device counts once, the later file winning."""
    seen: dict[tuple[int, object], tuple] = {}
    for path in files:
        name = f"{path.parent.name}/{path.name}"
        for d in _objects(path):
            at, where = _stamp(d, "timestamp", "timestampMs"), _e7(d)
            if at is None or where is None:
                continue
            device = d.get("deviceTag")
            seen[round(at.timestamp() * 1000), device] = (
                at, *where, d.get("altitude"), d.get("accuracy"), d.get("source"), name)  # fmt: skip
    for (ms, device), (at, lat, lon, ele, accuracy, how, name) in seen.items():
        yield Fix(at, lat, lon, ele, accuracy, ext_id=f"{ms}:{device}",
                  details={"sensor": how, "device": device, "file": name})  # fmt: skip


def semantic_history(files: list[Path]) -> tuple[list[dict], list[dict]]:
    """(visits, trips) from monthly Semantic Location History files; for one start time the later file wins."""
    visits: dict[datetime, dict] = {}
    trips: dict[datetime, dict] = {}
    for path in files:
        for item in json.loads(path.read_bytes()).get("timelineObjects", []):
            thing = item.get("placeVisit") or item.get("activitySegment")
            if not thing:
                continue
            duration = thing.get("duration") or {}
            start = _stamp(duration, "startTimestamp", "startTimestampMs")
            end = _stamp(duration, "endTimestamp", "endTimestampMs")
            if start is None or end is None:
                continue
            if "placeVisit" in item:
                place = thing.get("location") or {}
                where = _e7(place) or _e7(thing, "centerLatE7", "centerLngE7")
                if where is None:
                    continue
                kind = str(place.get("semanticType") or "").removeprefix("TYPE_").lower() or None
                visits[start] = dict(start_at=start, end_at=end, lat=where[0], lon=where[1], name=place.get("name"),
                                     address=place.get("address"), place_id=place.get("placeId"), kind=kind)  # fmt: skip
            else:
                a, b = _e7(thing.get("startLocation") or {}), _e7(thing.get("endLocation") or {})
                if a is None or b is None:
                    continue
                metres = thing.get("distance", (thing.get("waypointPath") or {}).get("distanceMeters"))
                trips[start] = dict(start_at=start, end_at=end, start_lat=a[0], start_lon=a[1], end_lat=b[0],
                                    end_lon=b[1], mode=thing.get("activityType"), distance_m=metres)  # fmt: skip
    return list(visits.values()), list(trips.values())


def location_history_files(roots: list[Path]) -> tuple[list[Path], list[Path]]:
    """(raw position files, semantic files) under Takeout folders, oldest first so that newer ones win."""
    raw, semantic = [], []
    for root in roots:
        for p in root.rglob("*.json"):
            if p.name.endswith("Records.json") or p.name.endswith("Location History.json"):
                raw.append(p)
            elif "Semantic Location History" in p.parts:
                semantic.append(p)
    by_age = lambda p: (p.stat().st_mtime_ns, str(p))
    return sorted(raw, key=by_age), sorted(semantic, key=by_age)


# --- the Timeline export from the Google Maps app on iOS ------------------------------------------------------------

_GEO = re.compile(r"geo:(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")


def _geo(text: object) -> tuple[float, float] | None:
    m = _GEO.match(str(text or ""))
    return (float(m[1]), float(m[2])) if m and valid(float(m[1]), float(m[2])) else None


def timeline_export(path: Path) -> tuple[list[Fix], list[dict], list[dict]]:
    """(positions, visits, trips) of `location-history.json` / `Timeline.json` as iOS writes it: a list of entries, each a
    `visit`, an `activity` or a `timelinePath`. A visit also gives a position at its start and end, since no path is
    recorded while staying put. Android writes a different layout, which is refused."""
    entries = json.loads(path.read_bytes())
    if not isinstance(entries, list):
        raise ValueError("not an iOS Timeline export (a list of entries); Android's layout is not supported")
    fixes: dict[str, Fix] = {}
    visits: dict[datetime, dict] = {}
    trips: dict[datetime, dict] = {}

    def add(at: datetime, where: tuple[float, float], of: str) -> None:
        key = str(int(at.timestamp()))
        fixes[key] = Fix(at, *where, ext_id=key, details={"from": of})

    for e in entries:
        start, end = _time(e.get("startTime")), _time(e.get("endTime"))
        if start is None or end is None:
            continue
        for p in e.get("timelinePath") or []:
            where = _geo(p.get("point"))
            minutes = _num(p.get("durationMinutesOffsetFromStartTime"))
            if where and minutes is not None:
                add(start + timedelta(minutes=minutes), where, "path")
        if "visit" in e:
            top = e["visit"].get("topCandidate") or {}
            where = _geo(top.get("placeLocation"))
            if where:
                kind = str(top.get("semanticType") or "").lower()
                visits[start] = dict(start_at=start, end_at=end, lat=where[0], lon=where[1], name=None, address=None,
                                     place_id=top.get("placeID"), kind=None if kind in ("", "unknown") else kind)  # fmt: skip
                add(start, where, "visit")
                add(end, where, "visit")
        if "activity" in e:
            act = e["activity"]
            a, b = _geo(act.get("start")), _geo(act.get("end"))
            if a and b:
                mode = str((act.get("topCandidate") or {}).get("type") or "")
                trips[start] = dict(start_at=start, end_at=end, start_lat=a[0], start_lon=a[1], end_lat=b[0], end_lon=b[1],
                                    mode=mode or None, distance_m=_num(act.get("distanceMeters")))  # fmt: skip
    return list(fixes.values()), list(visits.values()), list(trips.values())
