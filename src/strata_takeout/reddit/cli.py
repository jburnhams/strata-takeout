"""strata-takeout-reddit: keep schema `reddit` of the shared database in step with a Reddit data export (the unzipped folder of CSV files).

  sync [--force]                          every configured account; skipped when no export file changed
  ingest ACCOUNT FOLDER [--label L] [--username U] [--force]   one export folder
  doctor / set                            environment check / settings (strata-python)

Accounts are never defaulted: the job passes them, as setting `reddit_accounts` (env STRATA_TAKEOUT_REDDIT_ACCOUNTS), `id[:label]=folder[,...]`.
The owner's Reddit name is read from the export's `statistics.csv` (`--username` overrides). The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock
from strata_python.settings import Setting, Settings

APP = "reddit"
SETTINGS = Settings(
    "strata-takeout", [Setting("reddit_accounts", default="")]
)  # accounts and folders are the job's business


def accounts(spec: str) -> list[tuple[str, str | None, str]]:
    if not spec.strip():
        raise SystemExit(
            "no accounts: set STRATA_TAKEOUT_REDDIT_ACCOUNTS (id[:label]=folder,...) or use `ingest ACCOUNT FOLDER`"
        )
    out = []
    for part in spec.split(","):
        head, _, folder = part.strip().rpartition("=")
        if not head or not folder:
            raise ValueError(f"bad account {part!r}: want id[:label]=folder")
        aid, _, label = head.partition(":")
        out.append((aid, label or None, os.path.expanduser(folder)))
    return out


def _run(todo: list[tuple[str, str | None, str]], force: bool, username: str | None = None) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from .ingest import sync

    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-reddit.lock"), "a+"
    )
    with file_lock(lock):  # two syncs never interleave
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        for aid, label, folder in todo:
            with Session(engine) as s:
                res = sync(s, aid, folder, label, force, username)
                s.commit()  # the load's rows, replaced in one transaction (see transactions.py)
            if res is None:
                print(f"{aid}: unchanged")
            elif not res:
                print(f"{aid}: no Reddit export in {folder}")
            else:
                print(f"{aid}: " + ", ".join(f"{k} {v}" for k, v in sorted(res.items())))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-reddit")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load every configured account")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=lambda a: _run(accounts(SETTINGS.get("reddit_accounts")), a.force))
    i = sub.add_parser("ingest", help="load one export folder")
    i.add_argument("account")
    i.add_argument("folder")
    i.add_argument("--label")
    i.add_argument("--username")
    i.add_argument("--force", action="store_true")
    i.set_defaults(fn=lambda a: _run([(a.account, a.label, a.folder)], a.force, a.username))
    cli.add_doctor(sub, "strata-takeout-reddit", "0.1.0", ("strata_python.db", "sqlalchemy"))
    cli.add_set(sub, SETTINGS)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
