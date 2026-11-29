"""strata-takeout-posts: keep schema `posts` of the shared database in step with the reviews and activity notes in exports.

  sync ACCOUNT [--maps FILE] [--strava FILE] [--amazon FOLDER] [--label L] [--force]
        Google Maps reviews (Takeout `Maps (your places)/Reviews.json`), Strava `activities.csv`, Amazon's customer
        reviews folder (`Retail.CustomerReviews`); each one given is loaded, an unchanged one skipped
  doctor                                      environment check (strata-python)

The paths and account are the job's business, never a default. The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock

APP = "posts"
FLAGS = {"maps": "maps-review", "strava": "strava-activity", "amazon": "amazon-review"}


def _sync(a) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from .ingest import sync

    paths = {source: getattr(a, flag) for flag, source in FLAGS.items() if getattr(a, flag)}
    if not paths:
        print("nothing to load: give --maps, --strava or --amazon", file=sys.stderr)
        return 2
    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-posts.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        with Session(engine) as s:
            res = sync(s, a.account, paths, a.label, a.force)
            s.commit()
    for source, n in res.items():
        print(f"{a.account} {source}: " + ("unchanged" if n is None else "nothing to read" if n == 0 else f"{n} rows"))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-posts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load reviews and activity notes")
    s.add_argument("account")
    s.add_argument("--maps", help="Google Takeout Maps (your places)/Reviews.json")
    s.add_argument("--strava", help="Strava export activities.csv")
    s.add_argument("--amazon", help="Amazon export folder holding Retail.CustomerReviews")
    s.add_argument("--label")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=_sync)
    cli.add_doctor(sub, "strata-takeout-posts", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
