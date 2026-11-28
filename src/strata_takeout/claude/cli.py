"""strata-takeout-claude: keep schema `claude` of the shared database in step with a claude.ai data export (the unzipped folder).

  sync ACCOUNT FOLDER [--label L] [--force]   chats, design chats and Claude Code project threads; skipped when no export file changed
  doctor                                      environment check (strata-python)

The folder and account are the job's business, never a default. The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock

APP = "claude"


def _sync(a) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from .ingest import sync

    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-claude.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        with Session(engine) as s:
            res = sync(s, a.account, a.folder, a.label, a.force)
            s.commit()  # the load's rows, replaced in one transaction (see transactions.py)
    if res is None:
        print(f"{a.account}: unchanged")
    elif not res:
        print(f"{a.account}: no claude.ai export in {a.folder}")
    else:
        print(f"{a.account}: " + ", ".join(f"{k} {v}" for k, v in sorted(res.items())))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-claude")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load a claude.ai export folder")
    s.add_argument("account")
    s.add_argument("folder")
    s.add_argument("--label")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=_sync)
    cli.add_doctor(sub, "strata-takeout-claude", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
