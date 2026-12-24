"""strata-takeout-location: keep schema `location` of the shared database in step with what exports say about where the
owner was.

  sync ACCOUNT [--garmin DIR] [--strava DIR] [--google-photos DIR] [--google-activity DIR]
               [--google-location DIR]... [--timeline FILE]
               [--iphone-backup DIR --password-file FILE]
        Load what is new or changed from each one given, then rebuild duplicates, the merged timeline, stays and journeys
  doctor                                      environment check (strata-python)

The paths and account are the job's business, never a default. The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile
from pathlib import Path

from strata_python import cli
from strata_python.oslib import file_lock

APP = "location"
PHOTOS_DOMAIN, PHOTOS_DB = "CameraRollDomain", "Media/PhotoData/Photos.sqlite"


def _iphone(
    session, account: str, backup: Path, password_file: str | None, password_env: str, force: bool
) -> int | None:
    from strata_takeout.transactions import release
    from strata_takeout.whatsapp.ios_backup import fingerprint, open_backup

    from .ingest import account_of, replace_points, unchanged
    from .parse import iphone_photos

    password = os.environ.get(password_env)  # gitleaks:allow
    if password_file:
        password = Path(password_file).read_text(encoding="utf-8").strip()  # gitleaks:allow
    if not password:
        raise SystemExit(f"--iphone-backup needs --password-file or {password_env}")
    size, mtime, _ = fingerprint(str(backup))
    account_of(session, account)
    if not force and unchanged(session, account, "iphone-photos", "all", size, mtime):
        return None
    release(session)  # decrypting is slow
    with tempfile.TemporaryDirectory() as work:
        db = Path(work) / "Photos.sqlite"
        # the write-ahead log holds what the database file does not yet
        opened = open_backup(str(backup), password)
        opened.extract_file(relative_path=PHOTOS_DB, domain_like=PHOTOS_DOMAIN, output_filename=str(db))
        try:
            opened.extract_file(relative_path=PHOTOS_DB + "-wal", domain_like=PHOTOS_DOMAIN,
                                output_filename=str(db) + "-wal")  # fmt: skip
        except Exception as e:  # no log in this backup; the library raises bare exceptions
            print(f"iphone-photos: no write-ahead log ({type(e).__name__})", file=sys.stderr)
        n = replace_points(session, account, "iphone-photos", "all", iphone_photos(db), size, mtime)
    return n


def _sync(a) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from . import ingest, journeys, merge, parse

    roots = [Path(p) for p in a.google_location or [] if p]
    if not any((a.garmin, a.strava, a.google_photos, a.google_activity, a.iphone_backup, roots, a.timeline)):
        print("nothing to load: give at least one source", file=sys.stderr)
        return 2
    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-location.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        with Session(engine) as s:
            for source, root in (("garmin", a.garmin), ("strava", a.strava)):
                if root:
                    loaded, same, bad = ingest.activities(
                        s, a.account, source, Path(root), progress=print, workers=a.workers
                    )
                    s.commit()  # each source is whole on its own; parsing thousands of files is slow
                    print(f"{source}: {loaded} files loaded, {same} unchanged, {len(bad)} unreadable")
            if a.google_photos:
                files = sorted(Path(a.google_photos).rglob("*.json"))

                found: dict[str, dict] | None = None

                def one(p):
                    nonlocal found
                    fix = parse.photo_sidecar(p)
                    if fix is None:
                        return []
                    if found is None:  # only when something is actually being loaded: it reads every file
                        found = parse.cameras(Path(a.google_photos))
                    return [parse.with_camera(fix, found)]

                n = ingest.file_points(s, a.account, "google-photos", files, one, a.force)
                s.commit()
                print(f"google-photos: {'unchanged' if n is None else f'{n} positions'}")
            if a.google_activity:
                files = sorted(Path(a.google_activity).glob("*/My Activity.html"))
                n = ingest.file_points(s, a.account, "google-activity", files, parse.google_activity, a.force)
                s.commit()
                print(f"google-activity: {'unchanged' if n is None else f'{n} positions'}")
            if roots:
                got = ingest.location_history(s, a.account, roots, a.force)
                s.commit()
                print(
                    "google-records: "
                    + ("unchanged" if got is None else "{} positions, {} visits, {} trips".format(*got))
                )
            if a.timeline:
                got = ingest.timeline_export(s, a.account, Path(a.timeline), a.force)
                s.commit()
                print(
                    "google-timeline: "
                    + ("unchanged" if got is None else "{} positions, {} visits, {} trips".format(*got))
                )
            if a.iphone_backup:
                n = _iphone(s, a.account, Path(a.iphone_backup), a.password_file, a.password_env, a.force)
                s.commit()
                print(f"iphone-photos: {'unchanged' if n is None else f'{n} positions'}")
            copies = merge.duplicates(s, a.account)
            used = merge.timeline(s, a.account)
            merge.stays(s, a.account)
            s.commit()
            moved, stayed = journeys.rebuild(s, a.account)
            s.commit()
    print(f"{copies} duplicate recordings, {used} points in the timeline, {moved} journeys, {stayed} stays")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-location")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load positions and tracks, then merge")
    s.add_argument("account")
    s.add_argument("--garmin", help="folder of Garmin activity files (.zip with FIT, or FIT/GPX/TCX)")
    s.add_argument("--strava", help="Strava export activities folder")
    s.add_argument("--google-photos", help="Google Takeout Google Photos folder")
    s.add_argument("--google-activity", help="Google Takeout My Activity folder")
    s.add_argument("--google-location", action="append", help="Takeout folder holding Location History; repeatable")
    s.add_argument("--timeline", help="Timeline export from the Google Maps app on iOS")
    s.add_argument("--iphone-backup", help="encrypted iOS backup folder (camera roll positions)")
    s.add_argument("--password-file")
    s.add_argument("--password-env", default="STRATA_TAKEOUT_IOS_BACKUP_PASSWORD")
    s.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2), help="processes parsing files")
    s.add_argument("--force", action="store_true", help="reload photo and activity sources even if unchanged")
    s.set_defaults(fn=_sync)
    cli.add_doctor(sub, "strata-takeout-location", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
