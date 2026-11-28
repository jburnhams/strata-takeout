"""Readers for the three SMS backup formats: SMS Backup & Restore XML (SMS and MMS, media inline as base64), the old phone's
`SMSArchive.dat` (records of \\x01-separated fields with the text and the raw PDU) and `SMS.dat` (a CSV of raw PDUs).
Each yields plain dicts; the loader dedupes across files by `key`."""

import base64
import csv
import hashlib
import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from . import pdu

NULL = ("null", "", None)
BOX_IN, BOX_OUT = (
    1,
    2,
)  # SMS Backup & Restore `type` (1 inbox, 2 sent, 3 draft, 4 outbox, 5 failed, 6 queued) and MMS `msg_box` (1 inbox, 2 sent, 3 draft, 4 outbox)
OUTGOING = {2, 4, 5, 6}


def _s(v: str | None) -> str | None:
    return None if v in NULL else v


def _ms(v: str | None) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(v or "") / 1000, UTC) if v and int(v) > 0 else None
    except ValueError:
        return None


def make_key(address: str, at: datetime | None, box: int, body: str) -> str:
    """The identity of a message across cumulative backups: who, when (to the second), which way, what."""
    stamp = int(at.timestamp()) if at else 0
    return hashlib.sha1(f"{address}\x00{stamp}\x00{box}\x00{body}".encode()).hexdigest()


def norm_address(a: str | None) -> str:
    return re.sub(r"[ ()-]", "", a or "")


def xml_messages(path: Path) -> Iterator[dict]:
    """SMS and MMS of one SMS Backup & Restore file. MMS parts keep `data` as bytes (decoded from base64)."""
    for _ev, el in ET.iterparse(path, events=("end",)):
        if el.tag == "sms":
            box = int(el.get("type") or 1)
            at = _ms(el.get("date"))
            addr = norm_address(el.get("address"))
            body = el.get("body") or ""
            yield dict(
                key=make_key(addr, at, box, body), kind="sms", address=addr, contact_name=_s(el.get("contact_name")),
                from_me=box in OUTGOING, box=box, at=at, sent_at=_ms(el.get("date_sent")), read=el.get("read") == "1",
                subject=_s(el.get("subject")), body=body, protocol=_s(el.get("protocol")), recipients=None, parts=[],
            )  # fmt: skip
            el.clear()
        elif el.tag == "mms":
            box = int(el.get("msg_box") or 1)
            at = _ms(el.get("date"))
            addrs = [(a.get("address") or "", a.get("type") or "") for a in el.iter("addr")]
            parts = []
            for p in el.iter("part"):
                ct = p.get("ct") or ""
                if ct == "application/smil":
                    continue  # the layout, not content
                data = base64.b64decode(p.get("data")) if p.get("data") else None
                parts.append(dict(ct=ct, name=_s(p.get("cl")) or _s(p.get("name")), text=_s(p.get("text")), data=data))
            body = "\n".join(p["text"] for p in parts if p["ct"] == "text/plain" and p["text"])
            addr = norm_address(el.get("address"))
            sig = body + "".join(f"{p['ct']}{len(p['data'] or b'')}" for p in parts)
            yield dict(
                key=make_key(addr, at, box, "mms:" + sig), kind="mms", address=addr, contact_name=_s(el.get("contact_name")),
                from_me=box in OUTGOING, box=box, at=at, sent_at=_ms(el.get("date_sent")), read=el.get("read") == "1",
                subject=_s(el.get("sub")), body=body, protocol=None, recipients=json.dumps(addrs), parts=parts,
            )  # fmt: skip
            el.clear()


def _london(stamp: str) -> datetime | None:
    """`DDMMYYYYHHMMSS` local (UK) time as the old phone tool wrote it."""
    try:
        return datetime.strptime(stamp[:14], "%d%m%Y%H%M%S").replace(tzinfo=ZoneInfo("Europe/London")).astimezone(UTC)
    except ValueError:
        return None


def archive_messages(path: Path) -> Iterator[dict]:
    """`SMSArchive.dat`: fields tag, box, address, text, epoch seconds, ... the raw PDU last."""
    raw = path.read_bytes().decode("latin-1")
    for rec in raw.split("\x02"):
        f = rec.split("\x01")
        if len(f) < 5 or not f[4].isdigit():
            continue
        box = int(f[1]) if f[1].isdigit() else 1
        at = datetime.fromtimestamp(int(f[4]), UTC)
        addr = norm_address(f[2])
        yield dict(
            key=make_key(addr, at, BOX_OUT if box == 2 else BOX_IN, f[3]), kind="sms", address=addr, contact_name=None,
            from_me=box == 2, box=BOX_OUT if box == 2 else BOX_IN, at=at, sent_at=None, read=True, subject=None, body=f[3],
            protocol=None, recipients=None, parts=[],
        )  # fmt: skip


def pdu_messages(path: Path) -> Iterator[dict]:
    """`SMS.dat`: `TEL,flag,index,<hex pdu>,<DDMMYYYYHHMMSS>v` rows; the text comes from the PDU."""
    with open(path, newline="", encoding="latin-1") as f:
        for row in csv.reader(f):
            if len(row) < 5:
                continue
            p = pdu.decode(row[3])
            if p is None:
                continue
            at = p.at or _london(row[4])
            box = BOX_OUT if p.direction == "out" else BOX_IN
            addr = norm_address(p.address)
            yield dict(
                key=make_key(addr, at, box, p.text), kind="sms", address=addr, contact_name=None, from_me=box == BOX_OUT,
                box=box, at=at, sent_at=None, read=True, subject=None, body=p.text, protocol=None, recipients=None, parts=[],
            )  # fmt: skip


def detect(path: Path) -> str | None:
    """Which reader a file wants, from its first bytes (not its name)."""
    with open(path, "rb") as f:
        head = f.read(400)
    if b"<smses" in head or (head.lstrip().startswith(b"<?xml") and b"smses" in head):
        return "xml"
    if head.startswith(b"auto-archived"):
        return "archive"
    if re.match(rb"[A-Za-z]+,\d+,\d+,[0-9A-Fa-f]{20}", head):
        return "pdu"
    return None


READERS = {"xml": xml_messages, "archive": archive_messages, "pdu": pdu_messages}
