"""Readers: each turns one kind of export into `Recording`s (tracks) or `Fix`es (single positions)."""

import csv
import gzip
import html
import io
import json
import math
import os
import re
import sqlite3
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Recording:
    fixes: list[Fix]
    sport: str | None = None


def valid(lat: float | None, lon: float | None) -> bool:
    """A real position: in range, finite, and not the (0, 0) that exports write for "none"."""
    if lat is None or lon is None or not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    return abs(lat) <= 90 and abs(lon) <= 180 and (abs(lat) > 1e-6 or abs(lon) > 1e-6)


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
                fixes.append(Fix(at, lat, lon, _num(ele.text) if ele is not None else None))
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
            fixes.append(Fix(at.astimezone(UTC), lat, lon, ele))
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
    """The position of one Google Photos `.json` sidecar, only for items the owner's own phone uploaded or whose
    position the camera wrote: shared albums and partner sharing bring other people's whereabouts."""
    try:
        d = json.loads(path.read_bytes())
        taken = datetime.fromtimestamp(int(d["photoTakenTime"]["timestamp"]), UTC)
    except (ValueError, KeyError, TypeError, OSError, OverflowError):
        return None
    origin = d.get("googlePhotosOrigin") or {}
    if "fromPartnerSharing" in origin or "fromSharedAlbum" in origin:
        return None
    exif, shown = d.get("geoDataExif") or {}, d.get("geoData") or {}
    geo = exif if valid(exif.get("latitude"), exif.get("longitude")) else None
    if geo is None and "mobileUpload" in origin and valid(shown.get("latitude"), shown.get("longitude")):
        geo = shown
    if geo is None:
        return None
    url = str(d.get("url") or "")
    ext = url.rsplit("/", 1)[-1] or f"{d.get('title', path.name)}@{int(taken.timestamp())}"
    return Fix(taken, geo["latitude"], geo["longitude"], geo.get("altitude") or None, ext_id=ext)


# --- iPhone Photos.sqlite -------------------------------------------------------------------------

_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)


def iphone_photos(db: Path) -> Iterator[Fix]:
    """Positions of the camera roll's own photos (saved-from-app and received pictures carry no camera kind)."""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        query = (
            "SELECT a.ZUUID, a.ZDATECREATED, a.ZLATITUDE, a.ZLONGITUDE FROM ZASSET a "
            "JOIN ZADDITIONALASSETATTRIBUTES x ON x.ZASSET = a.Z_PK "
            "WHERE x.ZIMPORTEDBY IN (1, 2) AND a.ZLATITUDE IS NOT NULL AND a.ZDATECREATED IS NOT NULL"
        )
        for uuid, created, lat, lon in con.execute(query):
            if valid(lat, lon) and lat != -180:
                yield Fix(_APPLE_EPOCH + timedelta(seconds=created), lat, lon, ext_id=uuid)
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
    """Entries of a `My Activity.html` whose location came from the device (or Location History). The map link in the
    "Locations" section is that position: an area (its zoom level says how roughly) or a place. Home/work places and map links
    in the entry's own title (what was looked at) are not positions."""
    text = path.read_text(encoding="utf-8", errors="replace")
    for n, cell in enumerate(text.split('<div class="outer-cell')[1:]):
        if "<b>Locations:</b>" not in cell:
            continue
        head, tail = cell.split("<b>Locations:</b>", 1)
        tail = html.unescape(tail.split("<b>", 1)[0])
        if not re.search(r"From your (device|Location History)", tail):
            continue
        m, at = _CENTER.search(tail), _activity_time(head.replace(" ", " ").replace(" ", " "))
        place = _PLACE.search(tail) if m is None else None
        found = m or place
        if found is None or at is None or not valid(float(found[1]), float(found[2])):
            continue
        metres = PLACE_METRES if m is None else float(round(20_000_000 / 2 ** int(m[3] or 12)))
        yield Fix(at, float(found[1]), float(found[2]), accuracy_m=metres,
                  ext_id=f"{path.parent.name}:{int(at.timestamp())}:{n}")  # fmt: skip
