"""strata-takeout-iphone: keep schema `iphone` of the shared database in step with an encrypted iOS backup (the parts besides WhatsApp).

  sync ACCOUNT BACKUP [--force]    messages (iMessage/SMS), contacts, calendar and call history of one backup;
                                   skipped when the backup is unchanged since the last load
  doctor                           environment check (strata-python)

The password comes from the environment variable named by --password-env (default STRATA_TAKEOUT_IOS_BACKUP_PASSWORD)
or from --password-file, never a default. The backup is only read. The real database needs STRATA_DB_LIVE=1, also set by the job.
Needs the `[ios]` extra (iphone-backup-decrypt)."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock

APP = "iphone"


def _password(a) -> str:
    if a.password_file:
        with open(a.password_file) as f:
            return f.readline().rstrip("\n")
    pw = os.environ.get(a.password_env)
    if not pw:
        raise SystemExit(f"no backup password: set {a.password_env} or pass --password-file")
    return pw


def _sync(a) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from .ingest import sync_backup

    pw = _password(a)
    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-iphone.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        with Session(engine) as s:
            res = sync_backup(s, a.account, a.backup, pw, a.label, a.force, a.workdir)
            s.commit()  # the load's rows, replaced in one transaction (see transactions.py)
    if res is None:
        print(f"{a.account}: unchanged")
    elif not res:
        print(f"{a.account}: no iOS backup (or none of the databases) in {a.backup}")
    else:
        print(f"{a.account}: " + ", ".join(f"{k} {v}" for k, v in res.items()))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-iphone")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load one encrypted iOS backup")
    s.add_argument("account")
    s.add_argument("backup", help="the backup folder (holds Manifest.db)")
    s.add_argument("--label")
    s.add_argument(
        "--workdir", help="folder for the decrypted databases (a temporary one inside it, removed afterwards)"
    )
    s.add_argument("--password-env", default="STRATA_TAKEOUT_IOS_BACKUP_PASSWORD")
    s.add_argument("--password-file")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=_sync)
    cli.add_doctor(sub, "strata-takeout-iphone", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
