"""strata-takeout-pim: keep schema `pim` of the shared database in step with contact and calendar exports.

  sync [--force]            every configured account; an input unchanged since the last load is skipped
  ingest ACCOUNT PATH       one input: a vCard file or folder, a calendar (.ics) file or folder, an Outlook .pst (needs libpst's readpst), or a tree holding both
  doctor / set              environment check / settings (strata-python)

Accounts are never defaulted: the job passes them, as setting `pim_accounts` (env STRATA_TAKEOUT_PIM_ACCOUNTS), `id[:label]=path[,...]`; `pim_readpst` names the libpst
binary (default the name `readpst`), `pim_workdir` the scratch folder for a .pst export. The real database needs STRATA_DB_LIVE=1, also set by the job."""

import argparse
import os
import sys
import tempfile

from strata_python import cli
from strata_python.oslib import file_lock
from strata_python.settings import Setting, Settings

APP = "pim"
SETTINGS = Settings(
    "strata-takeout",
    [
        Setting("pim_accounts", default=""),
        Setting("pim_readpst", default="readpst"),
        Setting("pim_workdir", default=""),
    ],
)


def accounts(spec: str) -> list[tuple[str, str | None, str]]:
    if not spec.strip():
        raise SystemExit(
            "no accounts: set STRATA_TAKEOUT_PIM_ACCOUNTS (id[:label]=path,...) or use `ingest ACCOUNT PATH`"
        )
    out = []
    for part in spec.split(","):
        head, _, path = part.strip().partition("=")
        if not head or not path:
            raise ValueError(f"bad account {part!r}: want id[:label]=path")
        aid, _, label = head.partition(":")
        out.append((aid, label or None, os.path.expanduser(path)))
    return out


def _run(todo: list[tuple[str, str | None, str]], force: bool, workdir: str | None = None) -> int:
    from sqlalchemy.orm import Session
    from strata_python.db import Project, connect

    from . import ingest

    lock = open(
        os.path.join(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "strata-takeout-pim.lock"), "a+"
    )
    with file_lock(lock):
        engine = connect(APP)
        Project.load(__file__, APP).upgrade(engine)
        for aid, label, path in todo:
            with Session(engine) as s:
                res = ingest.sync(
                    s,
                    aid,
                    path,
                    label,
                    force,
                    workdir or SETTINGS.get("pim_workdir") or None,
                    SETTINGS.get("pim_readpst") or "readpst",
                )
                s.commit()  # the load's rows, replaced in one transaction (see transactions.py)
            for source, n in res.items():
                print(f"{aid} {source}: " + ("unchanged" if n is None else f"{n} rows"))
            if not res:
                print(f"{aid}: no contacts or calendars under {path}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-pim")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="load every configured account")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=lambda a: _run(accounts(SETTINGS.get("pim_accounts")), a.force))
    i = sub.add_parser("ingest", help="load one input for an account")
    i.add_argument("account")
    i.add_argument("path")
    i.add_argument("--label")
    i.add_argument("--force", action="store_true")
    i.add_argument("--workdir", help="scratch folder for a .pst export")
    i.set_defaults(fn=lambda a: _run([(a.account, a.label, a.path)], a.force, a.workdir))
    cli.add_doctor(sub, "strata-takeout-pim", "0.1.0", ("strata_python.db", "sqlalchemy"))
    cli.add_set(sub, SETTINGS)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
