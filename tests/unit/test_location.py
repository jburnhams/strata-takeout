"""Positions and tracks (schema `location`): invented exports through the readers, the loader and the merge."""

import gzip
import json
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.location import cli, codec, ingest, journeys, merge, parse
from strata_takeout.location.models import Journey, Point, Stay, Track, Trip, Visit

pytestmark = pytest.mark.db_app("location")
T0 = datetime(2020, 3, 1, 9, 0, tzinfo=UTC)


def gpx(path, start, count=10, step=10, sport="running"):
    pts = "".join(
        f'<trkpt lat="{51 + i / 1000}" lon="-1.0"><ele>10.5</ele>'
        f"<time>{(start + timedelta(seconds=i * step)).isoformat()}</time></trkpt>"
        for i in range(count)
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><type>{sport}</type><trkseg>{pts}</trkseg></trk></gpx>'
    )
    return path


def test_gpx_tcx_gzip_and_zip(tmp_path):
    g = gpx(tmp_path / "a.gpx", T0)
    (rec,) = parse.activity_file(g)
    assert (len(rec.fixes), rec.sport, rec.fixes[0].ele) == (10, "running", 10.5)
    tcx = (
        '  <TrainingCenterDatabase><Activities><Activity Sport="Biking"><Lap><Track><Trackpoint>'
        "<Time>2020-03-01T09:00:00Z</Time><Position><LatitudeDegrees>51.5</LatitudeDegrees>"
        "<LongitudeDegrees>-1.5</LongitudeDegrees></Position></Trackpoint><Trackpoint>"
        "<Time>2020-03-01T09:00:05Z</Time></Trackpoint></Track></Lap></Activity></Activities></TrainingCenterDatabase>"
    )
    packed = tmp_path / "b.tcx.gz"
    packed.write_bytes(gzip.compress(tcx.encode()))
    (rec,) = parse.activity_file(packed)
    assert [(f.lat, f.lon) for f in rec.fixes] == [(51.5, -1.5)]
    assert rec.sport == "Biking"
    zipped = tmp_path / "c.zip"
    with zipfile.ZipFile(zipped, "w") as z:
        z.write(g, "c.gpx")
    assert len(parse.activity_file(zipped)[0].fixes) == 10


def test_codec_and_thin():
    fixes = [parse.Fix(T0 + timedelta(seconds=i), 51.1234567, -1.0, None if i else 3.2) for i in range(95)]
    back = codec.unpack(codec.pack(fixes), T0)
    assert back[0] == (T0, 51.1234567, -1.0, 3.2)
    assert back[-1] == (T0 + timedelta(seconds=94), 51.1234567, -1.0, None)
    assert [int((f.at - T0).total_seconds()) for f in parse.thin(fixes)] == [0, 30, 60, 90, 94]


def sidecar(path, geo=None, exif=None, origin=None):
    d = {"title": path.stem, "photoTakenTime": {"timestamp": str(int(T0.timestamp()))}, "url": f"https://x/{path.stem}"}
    if geo:
        d["geoData"] = {"latitude": geo[0], "longitude": geo[1]}
    if exif:
        d["geoDataExif"] = {"latitude": exif[0], "longitude": exif[1]}
    if origin:
        d["googlePhotosOrigin"] = origin
    path.write_text(json.dumps(d))
    return path


def test_photo_sidecar_keeps_everything_and_says_what_is_doubtful(tmp_path):
    phone = {"mobileUpload": {"deviceType": "ANDROID_PHONE"}}
    own = parse.photo_sidecar(sidecar(tmp_path / "a.json", geo=(51, -1), origin=phone))
    assert (own.ext_id, own.doubt, own.details["device"]) == ("a", None, "ANDROID_PHONE")
    assert parse.photo_sidecar(sidecar(tmp_path / "b.json", exif=(52, -2))).lat == 52
    assert parse.photo_sidecar(sidecar(tmp_path / "c.json", geo=(51, -1))).doubt == "placed-by-google"
    partner = parse.photo_sidecar(sidecar(tmp_path / "d.json", exif=(52, -2), origin={"fromPartnerSharing": {}}))
    assert partner.doubt == "partner-sharing"
    assert parse.photo_sidecar(sidecar(tmp_path / "e.json", geo=(0, 0), origin=phone)) is None
    found = {str(tmp_path / "a"): {"make": "Acme", "model": "One"}}
    assert parse.with_camera(own, found).details["model"] == "One"


def test_google_activity_marks_what_is_not_the_device(tmp_path):
    def cell(when, where, source):
        return (
            f'<div class="outer-cell"><div>Searched for <a href="https://maps.example/@10.0,10.0,17z">x</a><br>{when}<br></div>'
            f'<div><b>Locations:</b><br>At <a href="https://maps.example/?center={where}&amp;zoom=12">this area</a>'
            f" - From your {source}<br><b>Why</b></div></div>"
        )

    page = tmp_path / "Maps" / "My Activity.html"
    page.parent.mkdir()
    page.write_text(
        cell("8 Jun 2017, 20:54:22 BST", "51.500000,-1.200000", "device")
        + cell("9 Jun 2017, 10:00:00 GMT", "52.000000,-1.000000", "places (Home)")
    )
    fix, home = parse.google_activity(page)
    assert (fix.doubt, home.doubt, home.details["basis"]) == (None, "not-the-device", "From your places (Home)")
    at_place = cell("8 Jun 2017, 20:54:22 GMT", "0", "device").replace(
        "center=0&amp;zoom=12", "api=1&amp;query=53.1,-2.1"
    )
    other = tmp_path / "Search" / "My Activity.html"
    other.parent.mkdir()
    other.write_text(at_place)
    assert [(f.lat, f.accuracy_m) for f in parse.google_activity(other)] == [(53.1, 100.0)]
    assert (fix.lat, fix.lon, fix.at) == (51.5, -1.2, datetime(2017, 6, 8, 19, 54, 22, tzinfo=UTC))
    assert fix.accuracy_m == 4883


def test_iphone_photos_marks_other_cameras(tmp_path):
    db = tmp_path / "Photos.sqlite"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE ZASSET (Z_PK INTEGER, ZUUID TEXT, ZDATECREATED REAL, ZLATITUDE REAL, ZLONGITUDE REAL);"
        "CREATE TABLE ZADDITIONALASSETATTRIBUTES (ZASSET INTEGER, ZIMPORTEDBY INTEGER);"
        "CREATE TABLE ZEXTENDEDATTRIBUTES (ZASSET INTEGER, ZCAMERAMAKE TEXT, ZCAMERAMODEL TEXT);"
        "INSERT INTO ZEXTENDEDATTRIBUTES VALUES (1,'Acme','One');"
        "INSERT INTO ZASSET VALUES (1,'mine',0,51.0,-1.0),(2,'none',0,-180,-180),(3,'received',0,40.0,2.0);"
        "INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (1,1),(2,1),(3,9);"
    )
    con.commit()
    con.close()
    fix, other = parse.iphone_photos(db)
    assert (fix.doubt, other.doubt) == (None, "not-this-camera")
    assert (fix.details["model"], other.details["model"]) == ("One", None)
    assert (fix.ext_id, fix.at) == ("mine", datetime(2001, 1, 1, tzinfo=UTC))


def test_load_merge_and_reload(db_env, db_engine, tmp_path):
    garmin, strava = tmp_path / "garmin", tmp_path / "strava" / "activities"
    gpx(garmin / "2020" / "1.gpx", T0, count=60, step=10)
    gpx(strava / "9.gpx", T0 + timedelta(seconds=5), count=50, step=10, sport="Run")
    gpx(strava / "10.gpx", T0 + timedelta(days=1), sport="Ride")
    (strava / "broken.gpx").write_text("<gpx")
    with Session(db_engine) as s:
        assert ingest.activities(s, "me", "garmin", garmin)[:2] == (1, 0)
        assert ingest.activities(s, "me", "strava", strava)[2] == ["broken.gpx"]
        ingest.replace_points(s, "me", "google-activity", "all", [parse.Fix(T0, 10, 10, ext_id="same-time"),
                              parse.Fix(T0 + timedelta(days=2), 11, 11, ext_id="alone")])  # fmt: skip
        assert merge.duplicates(s, "me") == 1
        used = merge.timeline(s, "me")
        s.commit()
        got = set(s.execute(select(Point.source, Point.ext_id).where(Point.used)))
        assert got == {("garmin", "2020/1.gpx"), ("strava", "10.gpx"), ("google-activity", "alone")}
        assert used == s.scalar(select(func.count()).select_from(Point).where(Point.used))
        assert ingest.activities(s, "me", "garmin", garmin)[:2] == (0, 1)
        gpx(garmin / "2020" / "1.gpx", T0, count=3)
        assert ingest.activities(s, "me", "garmin", garmin)[:2] == (1, 0)
        assert s.scalar(select(func.sum(Track.fixes)).where(Track.source == "garmin")) == 3


def test_parallel_parse(db_env, db_engine, tmp_path):
    for n in range(3):
        gpx(tmp_path / f"{n}.gpx", T0 + timedelta(days=n))
    with Session(db_engine) as s:
        assert ingest.activities(s, "me", "garmin", tmp_path, workers=2)[:2] == (3, 0)


def test_file_points_skips_unchanged(db_env, db_engine, tmp_path):
    f = sidecar(tmp_path / "a.json", exif=(51, -1))
    read = lambda p: [parse.photo_sidecar(p)]
    with Session(db_engine) as s:
        assert ingest.file_points(s, "me", "google-photos", [f], read) == 1
        assert ingest.file_points(s, "me", "google-photos", [f], read) is None
        assert ingest.file_points(s, "me", "google-photos", [f], read, force=True) == 1


def test_location_history_copies_are_united(db_env, db_engine, tmp_path):
    def at(seconds, accuracy, lat=510000000, **extra):
        return {"latitudeE7": lat, "longitudeE7": -10000000, "accuracy": accuracy,
                "timestamp": (T0 + timedelta(seconds=seconds)).isoformat(), **extra}  # fmt: skip

    old = tmp_path / "old" / "Location History"
    new = tmp_path / "new" / "Location History"
    for d in (old, new / "Semantic Location History" / "2020"):
        d.mkdir(parents=True)
    ms = {"latitudeE7": 520000000, "longitudeE7": -10000000, "timestampMs": str(int(T0.timestamp() - 3600) * 1000)}
    (old / "Location History.json").write_text(json.dumps({"locations": [ms, at(0, 50)]}, indent=1))
    (new / "Records.json").write_text(json.dumps({"locations": [at(1, 10, 511000000), at(600, 2000)]}, indent=1))
    where = {"latitudeE7": 510000000, "longitudeE7": -10000000}
    span = {"startTimestamp": "2020-03-01T09:00:00Z", "endTimestamp": "2020-03-01T10:00:00Z"}
    (new / "Semantic Location History" / "2020" / "2020_MARCH.json").write_text(
        json.dumps(
            {
                "timelineObjects": [
                    {"placeVisit": {"location": {**where, "name": "Hall", "semanticType": "TYPE_HOME"}, "duration": span}},
                    {"activitySegment": {"startLocation": where, "endLocation": where, "duration": span,
                                         "activityType": "WALKING", "distance": 100}},
                ]
            }
        )
    )  # fmt: skip
    roots = [tmp_path / "old", tmp_path / "new"]
    small = list(parse._objects(new / "Records.json", chunk=40))
    assert len(small) == 2
    with Session(db_engine) as s:
        assert ingest.location_history(s, "me", roots) == (4, 1, 1)
        assert ingest.location_history(s, "me", roots) is None
        got = s.execute(select(Point.lat, Point.accuracy_m).order_by(Point.at)).all()
        assert [tuple(r) for r in got] == [(52.0, None), (51.0, 50), (51.1, 10), (51.0, 2000)]
        assert s.scalar(select(Visit.kind)) == "home"
        assert s.scalar(select(Trip.mode)) == "WALKING"
        ingest.replace_points(
            s,
            "me",
            "google-activity",
            "all",
            [parse.Fix(T0 + timedelta(seconds=600), 1, 1, accuracy_m=100.0, ext_id="a")],
        )
        assert merge.timeline(s, "me") == 4  # the vague fix loses its window to the sharp one


def test_timeline_export_and_stays(db_env, db_engine, tmp_path):
    def entry(hour, end, **kind):
        return {
            "startTime": f"2020-03-01T{hour:02}:00:00.000+00:00",
            "endTime": f"2020-03-01T{end:02}:00:00.000+00:00",
            **kind,
        }

    export = tmp_path / "Timeline.json"
    export.write_text(
        json.dumps(
            [
                entry(9, 10, visit={"topCandidate": {"placeLocation": "geo:51.0,-1.0", "placeID": "p1", "semanticType": "Home"}}),
                entry(10, 11, activity={"start": "geo:51.0,-1.0", "end": "geo:51.1,-1.0", "distanceMeters": "1000",
                                        "topCandidate": {"type": "walking"}}),
                entry(10, 12, timelinePath=[{"point": "geo:51.05,-1.0", "durationMinutesOffsetFromStartTime": "30"}]),
            ]
        )
    )  # fmt: skip
    old = tmp_path / "old" / "Semantic Location History"
    old.mkdir(parents=True)
    where = {"latitudeE7": 510000000, "longitudeE7": -10000000, "placeId": "p1", "name": "Hall"}
    spans = [("09:05", "09:55"), ("14:00", "15:00")]
    old.joinpath("m.json").write_text(
        json.dumps({"timelineObjects": [
            {"placeVisit": {"location": where, "duration": {"startTimestamp": f"2020-03-01T{a}:00Z",
                                                            "endTimestamp": f"2020-03-01T{b}:00Z"}}}
            for a, b in spans]})
    )  # fmt: skip
    with Session(db_engine) as s:
        assert ingest.location_history(s, "me", [tmp_path / "old"]) == (0, 2, 0)
        assert ingest.timeline_export(s, "me", export) == (3, 1, 1)
        assert ingest.timeline_export(s, "me", export) is None
        assert merge.stays(s, "me") == 2
        got = s.execute(select(Visit.source, Visit.name, Visit.used).order_by(Visit.start_at, Visit.source)).all()
        assert [tuple(r) for r in got] == [
            ("google-timeline", "Hall", True),
            ("google-records", "Hall", False),
            ("google-records", "Hall", True),
        ]


def test_android_timeline_is_refused(tmp_path):
    f = tmp_path / "Timeline.json"
    f.write_text("{}")
    with pytest.raises(ValueError, match="iOS"):
        parse.timeline_export(f)


def test_doubtful_and_single_fix(db_env, db_engine, tmp_path):
    gpx(tmp_path / "g" / "long.gpx", T0 + timedelta(days=5), count=60)
    gpx(tmp_path / "g" / "one.gpx", T0 + timedelta(days=5, seconds=60), count=1)
    with Session(db_engine) as s:
        ingest.activities(s, "me", "garmin", tmp_path / "g")
        assert merge.duplicates(s, "me") == 1
        ingest.replace_points(s, "me", "google-photos", "all", [parse.Fix(T0, 1, 1, ext_id="a", doubt="shared-album")])
        ingest.replace_points(s, "me", "google-activity", "all", [parse.Fix(T0, 2, 2, ext_id="b")])
        merge.timeline(s, "me")
        got = set(s.execute(select(Point.ext_id).where(Point.used, Point.at == T0)).scalars())
        assert got == {"b"}


def test_merge_marks_in_pieces_and_can_change_its_mind(db_env, db_engine, monkeypatch):
    monkeypatch.setattr(merge, "PAGE", 2)
    monkeypatch.setattr(merge, "BATCH", 2)

    def used(s):
        return set(s.execute(select(Point.ext_id).where(Point.used)).scalars())

    with Session(db_engine) as s:
        weak = [parse.Fix(T0 + timedelta(minutes=10 * n), 1, 1, ext_id=f"w{n}") for n in range(5)]
        ingest.replace_points(s, "me", "google-activity", "all", weak)
        assert merge.timeline(s, "me") == 5
        better = [parse.Fix(T0 + timedelta(minutes=10 * n), 2, 2, ext_id=f"b{n}") for n in range(3)]
        ingest.replace_points(s, "me", "google-records", "all", better)
        assert merge.timeline(s, "me") == 5
        assert used(s) == {"b0", "b1", "b2", "w3", "w4"}


def test_missing_input_never_wipes(db_env, db_engine, tmp_path):
    with Session(db_engine) as s:
        ingest.replace_points(s, "me", "google-photos", "all", [parse.Fix(T0, 1, 1, ext_id="a")])
        for load in (
            lambda: ingest.file_points(s, "me", "google-photos", [], parse.google_activity),
            lambda: ingest.location_history(s, "me", [tmp_path / "gone"]),
            lambda: ingest.activities(s, "me", "garmin", tmp_path / "gone"),
        ):
            with pytest.raises(FileNotFoundError):
                load()
        assert s.scalar(select(func.count()).select_from(Point)) == 1
    assert parse.height(float("nan")) is None


def test_nothing_is_open_while_inputs_are_read(db_env, db_engine, tmp_path):
    for n in range(3):
        gpx(tmp_path / f"{n}.gpx", T0 + timedelta(days=n))
    with Session(db_engine) as s:
        ingest.account_of(s, "me")

        def slow():
            assert not s.in_transaction()
            yield parse.Fix(T0, 1, 1, ext_id="a")

        assert ingest.replace_points(s, "me", "google-photos", "all", slow()) == 1
        s.commit()
        ingest.activities(s, "me", "garmin", tmp_path)
        assert not s.in_transaction()


def test_cli_needs_a_source(capsys):
    assert cli.main(["sync", "me"]) == 2


def test_postgis_views_find_places_near(db_env, db_engine):
    if db_engine.dialect.name != "postgresql":
        with Session(db_engine) as s:  # SQLite has the tables without the spatial extras
            assert s.scalar(select(func.count()).select_from(Point)) == 0
        return
    with Session(db_engine) as s:
        ingest.replace_points(s, "me", "google-records", "all", [parse.Fix(T0, 51.0, -1.0, ext_id="near"),
                              parse.Fix(T0, 52.0, -1.0, ext_id="far")])  # fmt: skip
        near = "public.ST_SetSRID(public.ST_MakePoint(-1.0, 51.001), 4326)::public.geography"
        found = s.execute(text(f"SELECT ext_id FROM positions WHERE public.ST_DWithin(geog, {near}, 500)")).all()
        assert [r.ext_id for r in found] == ["near"]
        s.add(Visit(account="me", source="google-records", start_at=T0, end_at=T0 + timedelta(hours=1), lat=51.0,
                    lon=-1.0))  # fmt: skip
        ingest.replace_points(s, "me", "garmin", "all", [parse.Fix(T0, 51.0, -1.0, ext_id="run"),
                              parse.Fix(T0 + timedelta(seconds=30), 51.01, -1.0, ext_id="run2")])  # fmt: skip
        assert s.execute(text(f"SELECT count(*) FROM stops WHERE public.ST_DWithin(geog, {near}, 500)")).scalar() == 1
        assert s.execute(text("SELECT public.ST_NPoints(line) FROM track_lines")).scalars().all() == [1, 1]


def path(*legs):
    """Fixes every minute: (minutes, lat) pairs, standing at or moving to that latitude."""
    out, at, here = [], T0, legs[0][1]
    for minutes, lat in legs:
        for n in range(1, minutes + 1):
            out.append(journeys.Fix(at + timedelta(minutes=n), here + (lat - here) * n / minutes, -1.0, "x"))
        at, here = at + timedelta(minutes=minutes), lat
    return out


def test_segments_cut_stays_journeys_and_gaps():
    fixes = path((20, 51.0), (10, 51.05), (20, 51.05))
    fixes[5] = journeys.Fix(fixes[5].at, 52.0, -1.0, "x")  # one wild position, straight back
    kinds = [s.kind for s in journeys.segments(fixes)]
    assert kinds == ["stay", "journey", "stay"]
    assert all(f.lat < 51.5 for s in journeys.segments(fixes) for f in s.fixes)  # the wild one is gone
    later = journeys.Fix(fixes[-1].at + timedelta(hours=3), 53.0, -1.0, "x")
    assert [s.kind for s in journeys.segments([*fixes, later])] == ["stay", "journey", "stay", "gap"]
    quiet = journeys.Fix(fixes[-1].at + timedelta(hours=9), 51.05, -1.0, "x")  # silent, but not moved
    assert [s.kind for s in journeys.segments([*fixes, quiet])] == ["stay", "journey", "stay"]
    assert journeys.speed_mode(path((1, 51.0), (10, 51.1))) == "vehicle"
    assert journeys.speed_mode(path((1, 51.0), (10, 56.0))) == "flying"
    assert journeys.speed_mode(path((1, 51.0), (1, 51.1), (10, 51.0))) != "flying"  # there and back: a jump


def test_rebuild_makes_an_activity_one_journey(db_env, db_engine, tmp_path):
    gpx(tmp_path / "1.gpx", T0 + timedelta(hours=1))
    with Session(db_engine) as s:
        ingest.account_of(s, "me")
        ingest.activities(s, "me", "garmin", tmp_path)
        track = s.execute(select(Track)).scalar_one()
        near = [parse.Fix(T0 + timedelta(minutes=n), track.min_lat, track.min_lon, ext_id=f"a{n}") for n in range(30)]
        ingest.replace_points(s, "me", "google-records", "all", near)
        s.add(Visit(account="me", source="google-records", start_at=T0, end_at=T0 + timedelta(hours=1),
                    lat=track.min_lat, lon=track.min_lon, name="Somewhere", used=True))  # fmt: skip
        merge.timeline(s, "me")
        s.commit()
        for _ in range(2):  # a rebuild replaces, never adds
            assert journeys.rebuild(s, "me") == (1, 1)
        got = s.execute(select(Journey)).scalar_one()
        assert (got.track_id, got.mode_from) == (track.id, "activity")
        assert s.execute(select(Stay.name)).scalar_one() == "Somewhere"
        if db_engine.dialect.name == "postgresql":
            assert s.execute(text("SELECT public.ST_NPoints(line) FROM journey_lines")).scalar() == got.fixes


def test_rebuild_labels_from_google_or_speed_and_marks_gaps(db_env, db_engine):
    def walk(start, lat, minutes=40):
        here = [(20, lat), (10, lat + 0.02), (10, lat + 0.02)][: 3 if minutes == 40 else 1]
        fixes = path(*here)
        return [parse.Fix(f.at + start, f.lat, f.lon, ext_id=f"{start}{n}") for n, f in enumerate(fixes)]

    with Session(db_engine) as s:
        fixes = [*walk(timedelta(0), 51.0), *walk(timedelta(hours=5), 52.0), *walk(timedelta(days=1), 53.0)]
        ingest.replace_points(s, "me", "google-records", "all", fixes)
        s.add(Trip(account="me", source="google-records", start_at=T0 + timedelta(minutes=20),
                   end_at=T0 + timedelta(minutes=30), start_lat=51, start_lon=-1, end_lat=51.02, end_lon=-1,
                   mode="IN_BUS", used=True))  # fmt: skip
        merge.timeline(s, "me")
        s.commit()
        journeys.rebuild(s, "me")
        got = s.execute(select(Journey).order_by(Journey.start_at)).scalars().all()
        assert [j.kind for j in got] == ["journey", "gap", "journey", "gap", "journey"]
        assert (got[0].mode, got[0].mode_from, got[0].legs[0]["mode"]) == ("bus", "google", "IN_BUS")
        assert (got[2].mode_from, got[2].track_id, got[2].legs) == ("speed", None, None)


def test_impossible_positions_are_left_out():
    fixes = path((5, 51.0))
    elsewhere = journeys.Fix(fixes[2].at + timedelta(seconds=1), 57.0, -1.0, "photos", 7)
    jumped: list[int] = []
    assert list(journeys.possible([*fixes[:3], elsewhere, *fixes[3:]], jumped)) == fixes
    assert jumped == [7]
    jumped.clear()
    wild = journeys.Fix(fixes[0].at - timedelta(seconds=1), 57.0, -1.0, "photos", 9)
    assert (list(journeys.possible([wild, *fixes], jumped)), jumped) == (fixes, [9])
    near = journeys.Fix(fixes[1].at, 51.001, -1.0, "photos", 8)
    other = journeys.Fix(fixes[1].at, 57.0, -1.0, "x", 10, "another")  # a second recording at the same time
    recorded = {("x", ""), ("x", "another")}
    own, off = journeys.on_track([fixes[0], fixes[1], near, elsewhere, other, fixes[4]], "x", "", recorded)
    assert (own, off) == ([fixes[0], fixes[1], fixes[4]], [7])
    assert journeys.on_track([fixes[0], elsewhere, other], "x", "", recorded) == ([fixes[0], elsewhere], [])


def test_rebuild_doubts_a_position_far_from_an_activity(db_env, db_engine, tmp_path):
    gpx(tmp_path / "1.gpx", T0 + timedelta(hours=1), count=3, step=700)  # gaps another source fills
    with Session(db_engine) as s:
        ingest.account_of(s, "me")
        ingest.activities(s, "me", "garmin", tmp_path)
        track = s.execute(select(Track)).scalar_one()
        far = parse.Fix(track.start_at + timedelta(seconds=350), track.min_lat + 5, track.min_lon, ext_id="far")
        ingest.replace_points(s, "me", "google-records", "all", [far])
        merge.timeline(s, "me")
        s.commit()
        for _ in range(2):
            journeys.rebuild(s, "me")
            got = s.execute(select(Journey)).scalar_one()
            assert got.sources == ["garmin"]
            assert s.execute(select(Point.doubt).where(Point.ext_id.like("%far"))).scalar_one() == "off-track"


def test_a_wild_first_position_of_a_recording_is_found_from_where_one_was_before():
    before = journeys.Fix(T0, 51.0, -1.0, "phone", 1)
    wild = journeys.Fix(T0 + timedelta(minutes=12), 42.0, -1.0, "watch", 2, "swim")
    real = journeys.Fix(wild.at + timedelta(seconds=10), 51.0, -1.0, "watch", 3, "swim")
    jumped: list[int] = []
    own, _ = journeys.on_track([wild, real], "watch", "swim", {("watch", "swim")}, before, jumped)
    assert (own, jumped) == ([real], [2])
    # reached after a long silence, but nothing can be reached from it
    start = [journeys.Fix(T0 + timedelta(minutes=n), 51.0, -1.0, "phone", 10 + n) for n in range(2)]
    far = journeys.Fix(T0 + timedelta(hours=2), 42.0, -1.0, "phone", 20)
    back = journeys.Fix(far.at + timedelta(seconds=10), 51.0, -1.0, "phone", 21)
    jumped.clear()
    assert list(journeys.possible([*start, far, back], jumped)) == [*start, back]
    assert jumped == [20]


def test_rebuild_drops_a_recordings_wild_first_position(db_env, db_engine, tmp_path):
    gpx(tmp_path / "1.gpx", T0 + timedelta(hours=1), count=3, step=700)
    path_ = tmp_path / "1.gpx"
    path_.write_text(path_.read_text().replace('lat="51.0"', 'lat="42.0"', 1))  # the watch had not found itself yet
    with Session(db_engine) as s:
        ingest.account_of(s, "me")
        ingest.activities(s, "me", "garmin", tmp_path)
        before = parse.Fix(T0 + timedelta(minutes=48), 51.0, -1.0, ext_id="before")
        ingest.replace_points(s, "me", "google-records", "all", [before])
        merge.timeline(s, "me")
        s.commit()
        journeys.rebuild(s, "me")
        got = s.execute(select(Journey).where(Journey.track_id.is_not(None))).scalar_one()
        assert got.distance_m < 1000
        assert s.execute(select(func.count()).select_from(Point).where(Point.doubt == "jump")).scalar_one() == 1


def test_a_lone_wild_position_is_left_out_and_marked():
    start = datetime(2025, 1, 1, tzinfo=UTC)

    def at(*spots):
        return [journeys.Fix(start + timedelta(minutes=m), lat, -1.0, "x", i) for i, (m, lat) in enumerate(spots)]

    def dropped(fixes):
        out: list[int] = []
        kept = [f.id for f in journeys.despike(fixes, out)]
        assert sorted([*kept, *out]) == [f.id for f in fixes]
        return out

    # 33 km and back in five minutes each way: over 180 km/h, though not faster than an airliner
    assert dropped(at((0, 51.0), (5, 51.3), (10, 51.0))) == [1]
    assert dropped(at((0, 51.0), (5, 51.3), (6, 51.3), (7, 51.3001), (12, 51.0))) == [1, 2, 3]
    assert dropped(at((0, 51.0), (60, 51.3), (62, 51.0))) == [1]  # a long silence, then straight back
    assert dropped(at((0, 51.0), (30, 51.3), (60, 51.0))) == []  # a drive there and back
    assert dropped(at((0, 51.0), (5, 51.3), (6, 51.3), (60, 51.0))) == []  # stayed, and drove home
    assert dropped(at((0, 51.0), (5, 51.3), (10, 51.6))) == []  # somewhere fast, not back
    assert dropped(at((0, 51.3), (5, 51.0))) == []


def test_a_label_the_speed_rules_out_is_replaced():
    start = datetime(2025, 1, 1, tzinfo=UTC)

    def label(mode, minutes, degrees, path_metres=None):
        fixes = [
            journeys.Fix(start, 51.0, -1.0, "x"),
            journeys.Fix(start + timedelta(minutes=minutes), 51.0 + degrees, -1.0, "x"),
        ]
        return journeys.sensible(mode, fixes, path_metres or journeys.length(fixes))

    assert label("passenger vehicle", 60, 5.0) == "flying"  # 556 km in an hour
    assert label("unknown", 60, 5.0) == "flying"
    assert label("train", 180, 5.0) == "train"
    assert label("train", 5, 0.5) == "train"  # too short to be a flight: left to be reviewed
    assert label("walking", 60, 0.3) == "vehicle"  # 33 km in an hour
    assert label("running", 60, 0.09) == "running"
    assert label("cycling", 60, 0.3) == "cycling"
    assert label("walking", 1, 0.008) == "walking"  # under a kilometre any speed is noise
