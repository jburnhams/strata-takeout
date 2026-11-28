"""Read an iOS WhatsApp `ChatStorage.sqlite` (Core Data: `ZWAMESSAGE`, `ZWACHATSESSION`, `ZWAMEDIAITEM`, ...).
Read-only, standard library only, tolerant of versions (a column that is not there reads as NULL). Yields the same
row dicts as `parse.messages` so `ingest` loads both alike. Never prints or logs message text."""

import mimetypes
import os
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

from . import parse

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=UTC)
# ZMESSAGETYPE -> kind. WhatsApp's own codes; unknown ones load as `other` with the raw code kept.
KINDS = {
    0: "text",
    1: "image",
    2: "video",
    3: "audio",
    4: "contact",
    5: "location",
    6: "system",
    7: "text",  # a message carrying a link preview
    8: "document",
    10: "system",
    11: "gif",
    14: "deleted",
    15: "sticker",
}


def to_time(secs) -> datetime | None:
    if not isinstance(secs, int | float) or isinstance(secs, bool):
        return None
    try:
        t = APPLE_EPOCH + timedelta(seconds=secs)
    except OverflowError:
        return None
    return t if 2001 <= t.year <= 2100 else None


def _cols(con: sqlite3.Connection, table: str) -> set[str]:
    return parse.columns(con, table)


def messages(con: sqlite3.Connection, found: parse.MediaIndex | dict[str, str]) -> Iterator[dict]:
    mc, sc = _cols(con, "ZWAMESSAGE"), _cols(con, "ZWACHATSESSION")
    if not {"Z_PK", "ZCHATSESSION"} <= mc or "ZCONTACTJID" not in sc:
        raise ValueError("no ZWAMESSAGE/ZWACHATSESSION tables: not a ChatStorage.sqlite this loader understands")
    mi, gm = _cols(con, "ZWAMEDIAITEM"), _cols(con, "ZWAGROUPMEMBER")

    def m(n: str) -> str:
        return f"m.{n}" if n in mc else f"NULL AS {n}"

    def i(n: str) -> str:
        return f"i.{n}" if n in mi else f"NULL AS {n}"

    media_join = "LEFT JOIN ZWAMEDIAITEM i ON i.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mi else ""
    member_join = (
        "LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER" if "ZMEMBERJID" in gm and "ZGROUPMEMBER" in mc else ""
    )
    sender = "g.ZMEMBERJID" if member_join else "NULL"
    sql = (
        f"SELECT m.Z_PK AS pk, s.ZCONTACTJID AS chat, {m('ZISFROMME')}, {m('ZSTANZAID')}, {m('ZMESSAGEDATE')},"
        f" {m('ZMESSAGETYPE')}, {m('ZMESSAGESTATUS')}, {m('ZTEXT')}, {m('ZFROMJID')}, {m('ZSTARRED')}, {sender} AS member,"
        f" {i('ZMEDIALOCALPATH')}, {i('ZFILESIZE')}, {i('ZMOVIEDURATION')}, {i('ZLATITUDE')}, {i('ZLONGITUDE')},"
        f" {i('ZTITLE')}, {i('ZVCARDNAME')}"
        f" FROM ZWAMESSAGE m JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION {media_join} {member_join}"
        " WHERE s.ZCONTACTJID IS NOT NULL ORDER BY m.Z_PK"
    )
    seen: set[int] = set()
    for r in con.execute(sql):
        if r["pk"] in seen:  # a message with two media rows loads once
            continue
        seen.add(r["pk"])
        type_code = parse.to_int(r["ZMESSAGETYPE"])
        kind = KINDS.get(type_code if type_code is not None else 0, "other")
        path = r["ZMEDIALOCALPATH"] or None
        file = found.get(os.path.basename(path)) if path else None
        is_group = r["chat"].endswith("@g.us")
        from_me = bool(r["ZISFROMME"])
        sender_jid = None if from_me or not is_group else (r["member"] or r["ZFROMJID"] or None)
        text = r["ZTEXT"] if r["ZTEXT"] != "" else None
        has_media = bool(path) or kind in {"image", "video", "audio", "document", "gif", "sticker"}
        # a media message's own text is its caption
        caption, text = (text, None) if has_media and kind not in {"text", "location", "contact"} else (None, text)
        yield dict(
            row_id=r["pk"],
            chat_jid=r["chat"],
            key_id=r["ZSTANZAID"],
            from_me=from_me,
            sender_jid=sender_jid,
            at=to_time(r["ZMESSAGEDATE"]),
            kind=kind,
            type_code=type_code,
            status=parse.to_int(r["ZMESSAGESTATUS"]),
            text=text,
            caption=caption,
            media_mime=(mimetypes.guess_type(path)[0] if path else None),
            media_name=r["ZTITLE"] or r["ZVCARDNAME"] or None,
            media_size=parse.clean_size(r["ZFILESIZE"]),
            media_seconds=parse.to_int(r["ZMOVIEDURATION"]),
            media_hash=None,
            media_path=path,
            media_file=file,
            latitude=parse._coord(r["ZLATITUDE"], kind),  # pyright: ignore[reportPrivateUsage]
            longitude=parse._coord(r["ZLONGITUDE"], kind),  # pyright: ignore[reportPrivateUsage]
            starred=bool(r["ZSTARRED"]),
        )


def subjects(con: sqlite3.Connection) -> dict[str, str]:
    """group jid -> subject (the chat session's partner name)."""
    if not {"ZCONTACTJID", "ZPARTNERNAME"} <= _cols(con, "ZWACHATSESSION"):
        return {}
    return {
        r[0]: r[1]
        for r in con.execute(
            "SELECT ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION"
            " WHERE ZCONTACTJID LIKE '%@g.us' AND ZPARTNERNAME IS NOT NULL"
        )
    }


def participants(con: sqlite3.Connection) -> list[dict]:
    if not {"ZMEMBERJID", "ZCHATSESSION"} <= _cols(con, "ZWAGROUPMEMBER"):
        return []
    admin = "g.ZISADMIN" if "ZISADMIN" in _cols(con, "ZWAGROUPMEMBER") else "NULL"
    return [
        dict(group_jid=r[0], jid=r[1], is_admin=None if r[2] is None else bool(r[2]))
        for r in con.execute(
            f"SELECT s.ZCONTACTJID, g.ZMEMBERJID, {admin} FROM ZWAGROUPMEMBER g"
            " JOIN ZWACHATSESSION s ON s.Z_PK = g.ZCHATSESSION WHERE g.ZMEMBERJID IS NOT NULL AND s.ZCONTACTJID IS NOT NULL"
        )
    ]


def contacts(con: sqlite3.Connection) -> list[dict]:
    """People the database names: the chat partners (the saved name, `display_name`) and the push names others chose
    for themselves (`wa_name`)."""
    out: dict[str, dict] = {}
    if {"ZCONTACTJID", "ZPARTNERNAME"} <= _cols(con, "ZWACHATSESSION"):
        for jid, name in con.execute(
            "SELECT ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION WHERE ZCONTACTJID LIKE '%@s.whatsapp.net'"
        ):
            out[jid] = dict(jid=jid, number=jid.split("@")[0], display_name=name, wa_name=None, is_whatsapp_user=True)
    if {"ZJID", "ZPUSHNAME"} <= _cols(con, "ZWAPROFILEPUSHNAME"):
        for jid, push in con.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID IS NOT NULL"):
            c = out.setdefault(
                jid, dict(jid=jid, number=jid.split("@")[0], display_name=None, wa_name=None, is_whatsapp_user=True)
            )
            c["wa_name"] = push
    return list(out.values())
