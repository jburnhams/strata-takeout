"""Readers for the files the `posts` schema loads. Each yields plain dicts (the `messages` columns but `account`/`source`);
nothing here touches the database. Text is kept as exported.

  maps-review     Google Takeout `Maps (your places)/Reviews.json`: GeoJSON features whose `properties` hold the date,
                  the star rating, the place (`location.name`, `.address`), the review text and any answered questions.
                  A rating without text is kept (the views leave out rows without text).
  strava-activity Strava's `activities.csv`: the activity's name (`title`, unless it is the app's own "Morning Run"
                  kind of name), its description (`body`) and private note (`note`); `about` is the activity type.
  amazon-review   Amazon's `Retail.CustomerReviews.ReviewsVersions*` CSVs (a folder): every edit of a review is a row,
                  so each product's newest version is the one kept."""

import csv
import hashlib
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

Row = dict[str, Any]

# Strava names an activity after the time of day and its type ("Morning Run") until the person renames it. Only that
# exact shape is the app's: "Morning walk with friends" is the person's own title (review finding).
STRAVA_AUTO = re.compile(r"(Morning|Lunch|Afternoon|Evening|Night) (.+)")
STRAVA_TYPES = {
    "run",
    "ride",
    "swim",
    "walk",
    "hike",
    "workout",
    "weight training",
    "yoga",
    "virtual ride",
    "virtual run",
    "e-bike ride",
}


def strava_auto_name(name: str, activity_type: str | None) -> bool:
    """Whether `name` is the one Strava gave the activity: a time of day and the activity's type."""
    m = STRAVA_AUTO.fullmatch(name.strip())
    return m is not None and m.group(2).strip().lower() in STRAVA_TYPES | {(activity_type or "").strip().lower()}


STRAVA_DATE = "%b %d, %Y, %I:%M:%S %p"  # "Sep 12, 2021, 7:45:12 AM" (UTC in the export)


def _when(v: Any) -> datetime | None:
    if not isinstance(v, str) or not v.strip():
        return None
    s = v.strip()
    for parse in (
        lambda t: datetime.fromisoformat(t.replace("Z", "+00:00")),
        lambda t: datetime.strptime(t, STRAVA_DATE),
    ):
        try:
            d = parse(s)
        except ValueError:
            continue
        return d.replace(tzinfo=UTC) if d.tzinfo is None else d.astimezone(UTC)
    return None


def _text(v: Any) -> str | None:
    return v if isinstance(v, str) and v.strip() else None


def _int(v: Any) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def maps_reviews(path: Path) -> Iterator[Row]:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    for feature in data.get("features") or []:
        p = feature.get("properties") or {}
        loc = p.get("location") or {}
        url = _text(p.get("google_maps_url"))
        key = url or f"{p.get('date')}|{loc.get('name')}"
        yield dict(ext_id=hashlib.sha1(key.encode()).hexdigest(), at=_when(p.get("date")), about=_text(loc.get("name")),
                   title=None, body=_text(p.get("review_text_published")), note=None,
                   rating=_int(p.get("five_star_rating_published")), url=url, raw=json.dumps(feature, ensure_ascii=False))  # fmt: skip


def strava_activities(path: Path) -> Iterator[Row]:
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            name = _text(r.get("Activity Name"))
            yield dict(ext_id=str(r.get("Activity ID") or ""), at=_when(r.get("Activity Date")),
                       about=_text(r.get("Activity Type")), title=None if name and strava_auto_name(name, r.get("Activity Type")) else name,
                       body=_text(r.get("Activity Description")), note=_text(r.get("Activity Private Note")), rating=None,
                       url=None, raw=json.dumps(r, ensure_ascii=False))  # fmt: skip


def amazon_reviews(folder: Path) -> Iterator[Row]:
    csv.field_size_limit(1 << 26)  # a review text is one field
    newest: dict[str, dict[str, str]] = {}
    for p in sorted(folder.rglob("Retail.CustomerReviews.ReviewsVersions*.csv")):
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                asin = r.get("ASIN") or ""
                if asin and (
                    asin not in newest or (r.get("SubmissionTime") or "") >= (newest[asin].get("SubmissionTime") or "")
                ):
                    newest[asin] = r
    for asin, r in sorted(newest.items()):
        yield dict(ext_id=asin, at=_when(r.get("SubmissionTime")), about=_text(r.get("ProductName")), title=_text(r.get("Title")),
                   body=_text(r.get("Text")), note=None, rating=_int(r.get("StarRating")), url=None,
                   raw=json.dumps(r, ensure_ascii=False))  # fmt: skip


def amazon_files(folder: Path) -> list[Path]:
    return sorted(folder.rglob("Retail.CustomerReviews.ReviewsVersions*.csv"))


# source -> (reader, the files it reads under the given path, for the fingerprint)
READERS = {
    "maps-review": (maps_reviews, lambda p: [p] if p.is_file() else []),
    "strava-activity": (strava_activities, lambda p: [p] if p.is_file() else []),
    "amazon-review": (amazon_reviews, lambda p: amazon_files(p) if p.is_dir() else []),
}
