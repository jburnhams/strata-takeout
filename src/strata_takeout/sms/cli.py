"""strata-takeout-sms: keep schema `sms` of the shared database in step with a folder of phone SMS backups.

  sync ACCOUNT FOLDER [--media-dir DIR] [--force]   every backup file under FOLDER (SMS Backup & Restore XML, old phone .dat archives);
                                                    skipped when no file changed since the last load
  doctor                                            environment check (strata-python)

Messages repeated across backups are kept once. MMS media is written under --media-dir when given (for filecat). The folder, account and
media folder are the job's business, never a default. The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock

APP = "sms"


def _sync(a) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from .ingest import sync_folder

    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-sms.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        with Session(engine) as s:
            res = sync_folder(s, a.account, a.folder, a.label, a.force, a.media_dir)
            s.commit()  # the load's rows, replaced in one transaction (see transactions.py)
    if res is None:
        print(f"{a.account}: unchanged")
    elif not res:
        print(f"{a.account}: no SMS backup files in {a.folder}")
    else:
        print(f"{a.account}: " + ", ".join(f"{k} {v}" for k, v in res.items()))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-sms")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load a folder of SMS backups")
    s.add_argument("account")
    s.add_argument("folder")
    s.add_argument("--label")
    s.add_argument("--media-dir", help="where MMS attachments are written (relative paths are stored)")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=_sync)
    cli.add_doctor(sub, "strata-takeout-sms", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
