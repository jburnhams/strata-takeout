"""Read vCard (2.1/3.0/4.0) files into contact dicts. One file may hold many cards. Nothing is dropped: a card's complete text goes into `raw`."""

import re
from collections.abc import Iterator
from datetime import UTC, datetime

KINDS = {
    "EMAIL": "email",
    "TEL": "phone",
    "ADR": "address",
    "URL": "url",
    "BDAY": "date",
    "ANNIVERSARY": "date",
    "IMPP": "profile",
    "X-SOCIALPROFILE": "profile",
}
PROP = re.compile(r"^((?:[A-Za-z0-9\-]+\.)?)([A-Za-z0-9\-]+)((?:;[^:]*)*):(.*)$")


def unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", text).replace("\r\n", "\n").replace("\r", "\n").split("\n")


def unescape(v: str) -> str:
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def parts(v: str) -> list[str]:
    """Split a structured value on unescaped `;`."""
    return [unescape(p) for p in re.split(r"(?<!\\);", v)]


def label(params: str) -> str | None:
    """TYPE=home,pref / bare `HOME` (2.1) / TYPE=... parameters, joined; None when there are none."""
    types = []
    for p in params.split(";")[1:]:
        k, _, v = p.partition("=")
        if k.upper() == "TYPE" or not v:
            types += [t for t in (v or k).lower().split(",") if t and t not in ("pref", "internet", "voice")]
    return ",".join(types) or None


def stamp(v: str) -> datetime | None:
    for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y-%m-%dT%H:%M:%SZ", "%Y%m%d"):
        try:
            return datetime.strptime(v.strip(), fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def card(lines: list[str]) -> dict:
    c: dict = dict(values=[], categories=[], extra={})
    groups: dict[str, str] = {}  # item1 -> label from `item1.X-ABLabel`
    pending: list[tuple[str, dict]] = []
    for line in lines:
        m = PROP.match(line)
        if not m:
            continue
        group, name, params, value = m.group(1)[:-1], m.group(2).upper(), m.group(3), m.group(4)
        if name == "X-ABLABEL" and group:
            groups[group] = unescape(value).strip("_$!<>")
        elif name == "FN":
            c["display_name"] = unescape(value) or None
        elif name == "N":
            p = (parts(value) + [""] * 5)[:5]
            c.update(
                last=p[0] or None, first=p[1] or None, middle=p[2] or None, prefix=p[3] or None, suffix=p[4] or None
            )
        elif name == "NICKNAME":
            c["nickname"] = unescape(value) or None
        elif name == "ORG":
            c["organization"] = " / ".join(x for x in parts(value) if x) or None
        elif name == "TITLE":
            c["job_title"] = unescape(value) or None
        elif name == "NOTE":
            c["note"] = unescape(value) or None
        elif name == "UID":
            c["ext_id"] = value.strip() or None
        elif name == "CATEGORIES":
            c["categories"] += [unescape(x).strip() for x in re.split(r"(?<!\\),", value) if x.strip()]
        elif name == "REV":
            c["modified_at"] = stamp(value)
        elif name == "BDAY" and "birthday" not in c:
            c["birthday"] = value.strip() or None
        elif name in KINDS:
            v = ", ".join(x for x in parts(value) if x) if name == "ADR" else unescape(value)
            if v:
                pending.append((group, dict(kind=KINDS[name], value=v, label=label(params))))
        elif name not in ("BEGIN", "END", "VERSION", "PHOTO", "LOGO", "KEY", "PRODID"):
            c["extra"][name] = c["extra"].get(name, "") + ("; " if name in c["extra"] else "") + unescape(value)[:500]
    for group, v in pending:
        if group in groups:
            v["label"] = groups[group].lower() or v["label"]
        c["values"].append(v)
    return c


def contacts(path: str) -> Iterator[dict]:
    """Every card in a vCard file: contact fields, `values` [{kind, value, label}], `categories`, and `raw` = {"vcard": text, "extra": leftovers}."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = unfold(f.read())
    cur: list[str] | None = None
    for line in lines:
        u = line.strip().upper()
        if u == "BEGIN:VCARD":
            cur = []
        elif u == "END:VCARD" and cur is not None:
            c = card(cur)
            c["categories"] = ",".join(c["categories"]) or None
            c["raw"] = {"vcard": "\n".join(["BEGIN:VCARD", *cur, "END:VCARD"]), "extra": c.pop("extra") or None}
            if not c.get("display_name"):
                c["display_name"] = " ".join(x for x in (c.get("first"), c.get("last")) if x) or (
                    c["values"][0]["value"] if c["values"] else None
                )
            yield c
            cur = None
        elif cur is not None:
            cur.append(line)
