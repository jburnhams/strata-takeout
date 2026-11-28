"""strata-takeout-unified: the cross-platform views `unified.messages_all`, `unified.emails_all`, `unified.contacts_all`, `unified.events_all` and `unified.my_writing` (Postgres only).

  build         migrate schema `unified` and (re)create the views (messages_all over the chat schemas that exist now, emails_all over the gmail schema,
                my_writing over both); run it again after a new platform is loaded.
                --identities FILE replaces `unified.identities` (who the owner is: platform<TAB>address|name<TAB>value[<TAB>work] per line)
                first; without it the table is kept as it is
  doctor        environment check (strata-python)

The real database needs STRATA_DB_LIVE=1."""

import argparse
import sys

from strata_python import cli

APP = "unified"


def _build(a: argparse.Namespace) -> int:
    from sqlalchemy import text
    from strata_python.db import Project, connect

    from . import view

    ids = None
    if a.identities:
        with open(a.identities, encoding="utf-8") as f:
            ids = view.parse_identities(f.readlines())  # a bad file stops here, before anything changes
    engine = connect(APP)
    Project.load(__file__, APP).upgrade(engine)
    with engine.begin() as conn:
        if ids is not None:
            print(f"unified.identities: {view.load_identities(conn, ids)} rows")
        have = view.build(conn)
        mail = view.build_emails(conn)
        pim = view.build_pim(conn)
        mine = view.build_my_writing(conn)
        n_ids = conn.execute(text("SELECT count(*) FROM unified.identities")).scalar()
    print("unified.messages_all over: " + (", ".join(have) or "(no platform loaded yet)"))
    print("unified.emails_all over: " + ("gmail" if mail else "(gmail not loaded yet)"))
    print("unified.contacts_all over: " + (", ".join(pim["contacts"]) or "(nothing loaded yet)"))
    print("unified.events_all over: " + (", ".join(pim["events"]) or "(nothing loaded yet)"))
    print("unified.my_writing over: " + (", ".join(mine) or "(nothing loaded yet)"))
    if not n_ids:
        print(
            "note: unified.identities is empty, so my_writing has only WhatsApp/iMessage lines (pass --identities FILE)"
        )
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="strata-takeout-unified")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="migrate and (re)create the views")
    b.add_argument("--identities", metavar="FILE", help="replace unified.identities from this file first")
    b.set_defaults(fn=_build)
    cli.add_doctor(sub, "strata-takeout-unified", "0.1.0", ("strata_python.db", "sqlalchemy"))
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
