"""Reviews and activity notes (schema `posts`): synthetic exports (no real data) through the readers and the loader,
and the `posts` and `youtube` parts of the unified views."""

import csv
import json
import os

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session
from strata_python.db import Project
from strata_python.db.scratch import scratch_database
from strata_python.db.testing import test_migrations, test_schema_matches_models  # noqa: F401

from strata_takeout.posts import ingest, parse
from strata_takeout.posts.models import Message, Source
from strata_takeout.unified import view

pytestmark = pytest.mark.db_app("posts")


def maps_file(path, *features):
    path.write_text(json.dumps({"type": "FeatureCollection", "features": list(features)}))
    return path


def review(url, date, name, text=None, stars=4):
    p = {
        "date": date,
        "five_star_rating_published": stars,
        "google_maps_url": url,
        "location": {"name": name, "address": "1 High St"},
    }
    if text is not None:
        p["review_text_published"] = text
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [0.0, 51.0]}, "properties": p}


def strava_file(path, *rows):
    cols = [
        "Activity ID",
        "Activity Date",
        "Activity Name",
        "Activity Type",
        "Activity Description",
        "Activity Private Note",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return path


def amazon_folder(root, *rows):
    d = root / "Retail.CustomerReviews" / "datasets" / "Retail.CustomerReviews.ReviewsVersions4"
    d.mkdir(parents=True)
    cols = ["ASIN", "ProductName", "StarRating", "SubmissionTime", "Text", "Title", "VersionID"]
    with open(d / "Retail.CustomerReviews.ReviewsVersions4.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return root


@pytest.fixture
def exports(tmp_path):
    maps = maps_file(
        tmp_path / "Reviews.json",
        review("https://maps.example/?cid=1", "2021-05-01T10:00:00Z", "The Tea Rooms", "Lovely scones, slow service."),
        review("https://maps.example/?cid=2", "2022-06-02T09:00:00Z", "Car park", stars=2),  # a rating only
    )
    strava = strava_file(
        tmp_path / "activities.csv",
        ["11", "Sep 12, 2021, 7:45:12 AM", "Morning Run", "Run", "Legs heavy after the hills.", ""],
        ["12", "Oct 3, 2021, 6:10:00 PM", "Canal loop with the dog", "Run", "", "new shoes"],
        ["13", "Oct 4, 2021, 6:10:00 PM", "Evening Ride", "Ride", "", ""],
        ["14", "Oct 5, 2021, 7:00:00 AM", "Morning walk with friends", "Walk", "", ""],
    )
    amazon = amazon_folder(
        tmp_path / "amazon",
        ["B000000001", "Garden kneeler", "5", "2024-03-01T12:00:00Z", "First go.", "Good", "1"],
        ["B000000001", "Garden kneeler", "4", "2024-03-05T12:00:00Z", "Edited: still good after a week.", "Good", "2"],
        ["B000000002", "Hose reel", "3", "2024-04-01T12:00:00Z", "", "", "1"],
    )
    return {"maps-review": str(maps), "strava-activity": str(strava), "amazon-review": str(amazon)}


def test_readers(exports):
    maps = list(parse.maps_reviews(parse.Path(exports["maps-review"])))
    assert [(r["about"], r["body"], r["rating"]) for r in maps] == [
        ("The Tea Rooms", "Lovely scones, slow service.", 4),
        ("Car park", None, 2),
    ]
    assert maps[0]["at"].isoformat() == "2021-05-01T10:00:00+00:00" and maps[0]["ext_id"] != maps[1]["ext_id"]
    runs = list(parse.strava_activities(parse.Path(exports["strava-activity"])))
    assert [(r["title"], r["body"], r["note"], r["about"]) for r in runs] == [
        (None, "Legs heavy after the hills.", None, "Run"),  # the app's own name is not the person's
        ("Canal loop with the dog", None, "new shoes", "Run"),
        (None, None, None, "Ride"),
        ("Morning walk with friends", None, None, "Walk"),  # the person's own title, kept
    ]
    assert runs[0]["at"].isoformat() == "2021-09-12T07:45:12+00:00"
    amazon = list(parse.amazon_reviews(parse.Path(exports["amazon-review"])))
    assert [(r["ext_id"], r["body"], r["rating"]) for r in amazon] == [
        ("B000000001", "Edited: still good after a week.", 4),  # the newest version of the review
        ("B000000002", None, 3),
    ]


def test_sync_is_idempotent_per_source(db_session, exports, tmp_path):
    res = ingest.sync(db_session, "acct", exports, label="Main")
    assert res == {"maps-review": 2, "strava-activity": 4, "amazon-review": 2}
    assert db_session.scalar(select(func.count()).select_from(Message)) == 8
    assert ingest.sync(db_session, "acct", exports) == {
        "maps-review": None,
        "strava-activity": None,
        "amazon-review": None,
    }
    strava_file(
        parse.Path(exports["strava-activity"]), ["11", "Sep 12, 2021, 7:45:12 AM", "Morning Run", "Run", "x", ""]
    )
    os.utime(exports["strava-activity"], ns=(1, 1))  # a changed file: that source alone is reloaded
    assert ingest.sync(db_session, "acct", exports) == {
        "maps-review": None,
        "strava-activity": 1,
        "amazon-review": None,
    }
    assert db_session.scalar(select(func.count()).select_from(Message)) == 5
    assert {s.source: s.rows for s in db_session.scalars(select(Source))} == {
        "maps-review": 2,
        "strava-activity": 1,
        "amazon-review": 2,
    }
    assert ingest.sync(db_session, "acct", {"maps-review": str(tmp_path / "missing.json")}) == {"maps-review": 0}
    with pytest.raises(KeyError):
        ingest.sync(db_session, "acct", {"tweets": str(tmp_path)})


def test_unified_parts_for_posts_and_youtube(exports):
    with scratch_database(True) as url:
        eng = create_engine(url)
        try:
            for app in ("posts", "youtube", "unified"):
                Project.load(view.__file__, app).upgrade(eng)
            ps = create_engine(url, connect_args={"options": "-csearch_path=posts"})
            try:
                with Session(ps) as s, s.begin():
                    ingest.sync(s, "acct", exports)
            finally:
                ps.dispose()
            with eng.begin() as c:
                c.execute(text("INSERT INTO youtube.accounts (id) VALUES ('main')"))
                c.execute(
                    text(
                        "INSERT INTO youtube.videos (account, video_id, title, description) VALUES "
                        "('main','v1','Allotment tour','A walk round the beds in June.'), ('main','v2','Clip',NULL)"
                    )
                )
                c.execute(
                    text(
                        "INSERT INTO youtube.comments (account, comment_id, video_id, created_at, text) VALUES "
                        "('main','c1','v9','2020-01-01T10:00:00+00','Great tip, thanks')"
                    )
                )
                c.execute(
                    text(
                        "INSERT INTO youtube.live_chats (account, chat_id, video_id, created_at, text) VALUES "
                        "('main','l1','v8','2020-02-01T10:00:00+00','hello from Wales')"
                    )
                )
                assert {"posts", "youtube"} <= set(view.build(c))
                assert {"posts", "youtube"} <= set(view.build_my_writing(c))
            with eng.connect() as c:
                mine = c.execute(
                    text(
                        "SELECT platform, source, kind, detail, subject, text FROM unified.my_writing ORDER BY platform, source, text"
                    )
                ).all()
                n = c.execute(text("SELECT platform, count(*) FROM unified.messages_all GROUP BY 1 ORDER BY 1")).all()
            assert [tuple(r) for r in mine] == [
                (
                    "posts",
                    "amazon-review",
                    "post",
                    "amazon-review",
                    "Garden kneeler",
                    "Good\n\nEdited: still good after a week.",
                ),
                ("posts", "maps-review", "post", "maps-review", "The Tea Rooms", "Lovely scones, slow service."),
                ("posts", "strava-activity", "post", "strava-activity", "Run", "Canal loop with the dog\n\nnew shoes"),
                ("posts", "strava-activity", "post", "strava-activity", "Run", "Legs heavy after the hills."),
                ("posts", "strava-activity", "post", "strava-activity", "Walk", "Morning walk with friends"),
                ("youtube", "chat", "chat", "live-chat", None, "hello from Wales"),
                ("youtube", "comment", "comment", "comment", None, "Great tip, thanks"),
                ("youtube", "video", "post", "video-description", "Allotment tour", "A walk round the beds in June."),
            ]  # rows without text (a rating only, an app-named ride, an upload with no description) are left out
            assert [tuple(r) for r in n] == [("posts", 8), ("youtube", 4)]
        finally:
            eng.dispose()


@pytest.mark.parametrize(
    ("name", "kind", "auto"),
    [
        ("Morning Run", "Run", True),
        ("Evening Ride", "Ride", True),
        ("Lunch Stand Up Paddling", "Stand Up Paddling", True),  # the activity's own type
        ("Morning walk with friends", "Walk", False),  # the person's title, though it starts like one
        ("Morning walk", "Walk", False),  # Strava writes the type as given ("Walk"): a lower-case one is the person's
        ("Morning Walk", "Hike", False),  # not this row's type
        ("Night Run to the pier", "Run", False),
        ("Parkrun", "Run", False),
    ],
)
def test_strava_auto_names(name: str, kind: str, auto: bool) -> None:
    assert parse.strava_auto_name(name, kind) is auto
